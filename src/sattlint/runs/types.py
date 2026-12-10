"""Typed run-history records persisted by the runs store.

Mirrors the checks pipeline result shape (``application.checks``) without
importing it, keeping the persistence schema independent and versioned.

A record and its sidecars are read back from JSON written by this build or by
an older one, so every field arrives as an unproven value. Each payload has a
:class:`TypedDict` describing the stored shape, a decoder that proves the raw
mapping once, and a builder that turns the proven shape into the dataclass the
rest of SattLint uses.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import chain
from typing import Literal, NotRequired, TypedDict

from ..cache.decoding import (
    as_bool,
    as_int,
    as_json_array,
    as_json_object,
    as_number,
    as_str,
    known_value,
)
from ..core.timings import NamedTimings, PhaseTiming
from ..findings.analysis import AnalysisFinding, optional_text
from ..types import JsonObject, JsonValue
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

_RUN_STATUS_VALUES: tuple[RunStatus, ...] = (RUN_STATUS_OK, RUN_STATUS_FAILED, RUN_STATUS_CANCELLED)
_RUN_FAILURE_KIND_VALUES: tuple[RunFailureKind, ...] = ("target", "analyzer", "preflight")


def _status_field(payload: Mapping[str, JsonValue], key: str, *, default: RunStatus = RUN_STATUS_OK) -> RunStatus:
    """A run status, proven by membership in the known values."""
    value = _text_field(payload, key, default=default) or default
    return known_value(value, _RUN_STATUS_VALUES, error=f"run field {key!r} has an unsupported status {value!r}")


def _failure_kind_field(payload: Mapping[str, JsonValue]) -> RunFailureKind:
    """What a stored failure belongs to, proven by membership in the known kinds."""
    value = _text_field(payload, "kind", default="preflight") or "preflight"
    return known_value(value, _RUN_FAILURE_KIND_VALUES, error=f"run failure has an unsupported kind {value!r}")


def _text_field(payload: Mapping[str, JsonValue], key: str, *, default: str = "") -> str:
    """A required text field; a corrupt value rejects the record."""
    value = payload.get(key)
    if value is None:
        return default
    if not as_str(value):
        raise ValueError(f"run field {key!r} must be a string")
    return value


def _bool_field(payload: Mapping[str, JsonValue], key: str, *, default: bool = False) -> bool:
    value = payload.get(key)
    if value is None:
        return default
    if not as_bool(value):
        raise ValueError(f"run field {key!r} must be a boolean")
    return value


def _int_field(payload: Mapping[str, JsonValue], key: str, *, default: int = 0) -> int:
    value = payload.get(key)
    if value is None:
        return default
    if not as_int(value):
        raise ValueError(f"run field {key!r} must be an integer")
    return value


def _optional_int_field(payload: Mapping[str, JsonValue], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if not as_int(value):
        raise ValueError(f"run field {key!r} must be an integer or null")
    return value


def _optional_float_field(payload: Mapping[str, JsonValue], key: str) -> float | None:
    value = payload.get(key)
    if value is None:
        return None
    if not as_number(value):
        raise ValueError(f"run field {key!r} must be a number or null")
    return float(value)


def _text_sequence(value: JsonValue) -> list[str]:
    """The text values of a decoded list; a corrupt value rejects the record."""
    if value is None:
        return []
    if not as_json_array(value):
        raise ValueError("run field must be a list of strings")
    texts: list[str] = []
    for item in value:
        if not as_str(item):
            raise ValueError("run field must be a list of strings")
        texts.append(item)
    return texts


def _mapping_field(value: JsonValue) -> Mapping[str, JsonValue] | None:
    """A decoded object field, or ``None`` when the value is not one."""
    return value if as_json_object(value) else None


def _mapping_sequence(value: JsonValue) -> list[dict[str, JsonValue]]:
    """The objects of a decoded list, with every other value dropped."""
    if not as_json_array(value):
        return []
    return [item for item in value if as_json_object(item)]


def _phase_timings(values: Sequence[Mapping[str, JsonValue]]) -> tuple[PhaseTiming, ...]:
    """The readable phase timings of a decoded list; an unusable entry is skipped."""
    result: list[PhaseTiming] = []
    for item in values:
        phase = item.get("phase")
        duration_ms = item.get("duration_ms")
        if not as_str(phase) or not phase or not as_number(duration_ms):
            continue
        result.append(PhaseTiming(phase=phase, duration_ms=float(duration_ms)))
    return tuple(result)


def _timings_value(value: Mapping[str, JsonValue] | None) -> NamedTimings | None:
    """The millisecond values of a decoded timing object, or ``None`` when it has none."""
    if value is None:
        return None
    normalized: dict[str, float] = {}
    for key, item in value.items():
        if not as_number(item):
            continue
        normalized[key] = float(item)
    return NamedTimings.of(normalized) if normalized else None


def _named_timings(value: JsonValue) -> NamedTimings:
    """A decoded timing object, with an empty mapping when none survived."""
    return _timings_value(_mapping_field(value)) or NamedTimings()


def _json_timings(timings: NamedTimings) -> dict[str, JsonValue]:
    """A named-timing mapping with the JSON value type the writer needs."""
    return dict(timings.to_dict().items())


class AnalyzerPayload(TypedDict):
    """The stored shape of one analyzer result.

    A stored run keeps what the Results view renders plus the small identity and
    count fields the CLI reports for a stored run. Session output text, module
    trees, and stage timings stay in the live run. A failed analyzer keeps its
    message because it explains the run status.
    """

    key: str
    name: str
    status: str
    skip_reason: str | None
    issue_count: int | None
    duration_ms: float | None
    findings: Sequence[Mapping[str, JsonValue]]
    summary: NotRequired[str | None]
    report_kind: NotRequired[str | None]
    phase_timings_ms: NotRequired[Sequence[Mapping[str, JsonValue]]]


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

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "skip_reason": self.skip_reason,
            "issue_count": self.issue_count,
            "duration_ms": self.duration_ms,
            "findings": [finding.to_dict() for finding in self.findings],
            "report_kind": self.report_kind,
        }
        if self.status == "failed" and self.summary:
            payload["summary"] = self.summary
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunAnalyzerRecord:
        return _analyzer_record(_decode_analyzer_payload(payload))


def _decode_analyzer_payload(payload: Mapping[str, JsonValue]) -> AnalyzerPayload:
    return AnalyzerPayload(
        key=_text_field(payload, "key"),
        name=_text_field(payload, "name"),
        status=_text_field(payload, "status"),
        skip_reason=optional_text(payload.get("skip_reason")),
        issue_count=_optional_int_field(payload, "issue_count"),
        duration_ms=_optional_float_field(payload, "duration_ms"),
        findings=_mapping_sequence(payload.get("findings")),
        summary=optional_text(payload.get("summary")),
        report_kind=optional_text(payload.get("report_kind")),
        phase_timings_ms=_mapping_sequence(payload.get("phase_timings_ms")),
    )


def _analyzer_record(payload: AnalyzerPayload) -> RunAnalyzerRecord:
    return RunAnalyzerRecord(
        key=payload["key"],
        name=payload["name"],
        status=payload["status"],
        summary=payload.get("summary"),
        report_kind=payload.get("report_kind"),
        issue_count=payload["issue_count"],
        findings=tuple(AnalysisFinding.from_dict(finding) for finding in payload["findings"]),
        duration_ms=payload["duration_ms"],
        phase_timings_ms=_phase_timings(payload.get("phase_timings_ms", ())),
        skip_reason=payload["skip_reason"],
    )


class ModulePayload(TypedDict):
    """The stored shape of one module in a target's module tree."""

    name: str
    kind: str
    moduletype_name: str | None
    children: Sequence[ModulePayload]


@dataclass(frozen=True, slots=True)
class RunModuleRecord:
    name: str
    kind: str = ""
    moduletype_name: str | None = None
    children: tuple[RunModuleRecord, ...] = ()

    def to_dict(self) -> JsonObject:
        return {
            "name": self.name,
            "kind": self.kind,
            "moduletype_name": self.moduletype_name,
            "children": [child.to_dict() for child in self.children],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunModuleRecord:
        return _module_record(_decode_module_payload(payload))


def _decode_module_payload(payload: Mapping[str, JsonValue]) -> ModulePayload:
    return ModulePayload(
        name=_text_field(payload, "name"),
        kind=_text_field(payload, "kind"),
        moduletype_name=optional_text(payload.get("moduletype_name")),
        children=[_decode_module_payload(child) for child in _mapping_sequence(payload.get("children"))],
    )


def _module_record(payload: ModulePayload) -> RunModuleRecord:
    return RunModuleRecord(
        name=payload["name"],
        kind=payload["kind"],
        moduletype_name=payload["moduletype_name"],
        children=tuple(_module_record(child) for child in payload["children"]),
    )


class TargetPayload(TypedDict):
    """The stored shape of one analyzed target.

    The module tree and stage timings stay in memory while the run is produced;
    the Results view rebuilds the tree from finding module paths, so neither is
    written. A record an older build wrote may still carry them. The target load
    duration is written because history-based estimates reuse it.
    """

    target_name: str
    is_library: bool
    analyzers: Sequence[AnalyzerPayload]
    stage_timings_ms: NotRequired[Mapping[str, JsonValue] | None]
    graphics_timings_ms: NotRequired[Mapping[str, JsonValue] | None]
    module: NotRequired[ModulePayload | None]
    load_duration_ms: NotRequired[float | None]


@dataclass(frozen=True, slots=True)
class RunTargetRecord:
    target_name: str
    is_library: bool = False
    analyzers: tuple[RunAnalyzerRecord, ...] = ()
    stage_timings_ms: NamedTimings | None = None
    graphics_timings_ms: NamedTimings | None = None
    module: RunModuleRecord | None = None
    load_duration_ms: float | None = None

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {
            "target_name": self.target_name,
            "is_library": self.is_library,
            "analyzers": [analyzer.to_dict() for analyzer in self.analyzers],
        }
        if self.load_duration_ms is not None:
            payload["load_duration_ms"] = self.load_duration_ms
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunTargetRecord:
        return _target_record(_decode_target_payload(payload))


def _decode_target_payload(payload: Mapping[str, JsonValue]) -> TargetPayload:
    raw_module = payload.get("module")
    return TargetPayload(
        target_name=_text_field(payload, "target_name"),
        is_library=_bool_field(payload, "is_library"),
        analyzers=[_decode_analyzer_payload(item) for item in _mapping_sequence(payload.get("analyzers"))],
        stage_timings_ms=_mapping_field(payload.get("stage_timings_ms")),
        graphics_timings_ms=_mapping_field(payload.get("graphics_timings_ms")),
        module=_decode_module_payload(raw_module) if as_json_object(raw_module) else None,
        # Records written before target load timing was recorded have no value.
        load_duration_ms=_optional_float_field(payload, "load_duration_ms"),
    )


def _target_record(payload: TargetPayload) -> RunTargetRecord:
    module = payload.get("module")
    return RunTargetRecord(
        target_name=payload["target_name"],
        is_library=payload["is_library"],
        analyzers=tuple(_analyzer_record(analyzer) for analyzer in payload["analyzers"]),
        stage_timings_ms=_timings_value(payload.get("stage_timings_ms")),
        graphics_timings_ms=_timings_value(payload.get("graphics_timings_ms")),
        module=_module_record(module) if module is not None else None,
        load_duration_ms=payload.get("load_duration_ms"),
    )


class FailurePayload(TypedDict):
    """The stored shape of one reason a run did not complete."""

    kind: RunFailureKind
    message: str
    target: str
    analyzer: str
    path: str | None
    line: int | None
    column: int | None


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

    def to_dict(self) -> JsonObject:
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
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunFailure:
        return _failure_record(_decode_failure_payload(payload))


def _decode_failure_payload(payload: Mapping[str, JsonValue]) -> FailurePayload:
    return FailurePayload(
        kind=_failure_kind_field(payload),
        message=_text_field(payload, "message"),
        target=_text_field(payload, "target"),
        analyzer=_text_field(payload, "analyzer"),
        path=optional_text(payload.get("path")),
        line=_optional_int_field(payload, "line"),
        column=_optional_int_field(payload, "column"),
    )


def _failure_record(payload: FailurePayload) -> RunFailure:
    return RunFailure(
        kind=payload["kind"],
        message=payload["message"],
        target=payload["target"],
        analyzer=payload["analyzer"],
        path=payload["path"],
        line=payload["line"],
        column=payload["column"],
    )


class RecordPayload(TypedDict):
    """The stored shape of one run record, decoded once when it is read.

    A stored record carries the run identity and status, the targets and
    findings the Results view renders, the failure detail that explains an
    incomplete run, and the small counts the CLI reports. Session output text,
    module trees, and per-stage timings stay in the live run.
    """

    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    project_path: str
    #: Write order, independent of the wall clock. Records written before it
    #: existed load as zero and fall back to their run-id timestamp.
    sequence: int
    selected_analyzers: Sequence[str]
    cancelled: bool
    targets: Sequence[TargetPayload]
    project_analyzers: Sequence[AnalyzerPayload]
    output_lines: Sequence[str]
    output_line_count: int | None
    truncated: bool
    truncation_note: str | None
    status: RunStatus
    failures: Sequence[FailurePayload]
    failure_message: str | None
    reported_occurrences: int | None


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    project_path: str = ""
    #: Write order, independent of the wall clock. Zero means a record written
    #: before the field existed; listings fall back to the run-id timestamp.
    sequence: int = 0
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
    #: Every issue reported before the record cap dropped findings. ``None``
    #: means the record was not truncated and the stored findings are complete.
    reported_occurrence_count: int | None = None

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
    def reported_occurrences(self) -> int:
        """The occurrence count before record truncation dropped findings."""
        if self.reported_occurrence_count is None:
            return self.occurrence_count
        return self.reported_occurrence_count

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

    def to_dict(self) -> JsonObject:
        # A stored record carries the run identity and status, the targets and
        # findings the Results view renders, the failure detail that explains an
        # incomplete run, and the small counts the CLI reports. Session output
        # text, module trees, and per-stage timings stay in the live run. Each
        # nested record serializes through its own ``to_dict``.
        return {
            "schema_version": RUN_RECORD_SCHEMA_VERSION,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "project_tag": self.project_tag,
            "project_path": self.project_path,
            "sequence": self.sequence,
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
            "reported_occurrences": self.reported_occurrence_count,
        }

    @classmethod
    def from_v1(cls, payload: Mapping[str, JsonValue]) -> RunRecord:
        """Read a schema-1 record.

        Schema 1 predates the project-level analyzer bucket and every later
        field: ``project_analyzers``, the truncation bounds, and the failure
        status. All of them are additive with a default, so the same field
        reader applies. The record is rewritten with the current schema only
        when a later save writes it again.
        """
        return cls.from_dict(payload)

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunRecord:
        return _record(_decode_record_payload(payload))


def _decode_record_payload(payload: Mapping[str, JsonValue]) -> RecordPayload:
    return RecordPayload(
        run_id=_text_field(payload, "run_id"),
        started_at=_text_field(payload, "started_at"),
        finished_at=_text_field(payload, "finished_at"),
        project_tag=_text_field(payload, "project_tag"),
        project_path=_text_field(payload, "project_path"),
        sequence=_int_field(payload, "sequence"),
        selected_analyzers=_text_sequence(payload.get("selected_analyzers")),
        cancelled=_bool_field(payload, "cancelled"),
        targets=[_decode_target_payload(item) for item in _mapping_sequence(payload.get("targets"))],
        project_analyzers=[
            _decode_analyzer_payload(item) for item in _mapping_sequence(payload.get("project_analyzers"))
        ],
        output_lines=_text_sequence(payload.get("output_lines")),
        output_line_count=_optional_int_field(payload, "output_line_count"),
        # Records written before record bounds existed carry neither field.
        truncated=_bool_field(payload, "truncated"),
        truncation_note=optional_text(payload.get("truncation_note")),
        status=_status_field(payload, "status"),
        failures=[_decode_failure_payload(item) for item in _mapping_sequence(payload.get("failures"))],
        failure_message=optional_text(payload.get("failure_message")),
        reported_occurrences=_optional_int_field(payload, "reported_occurrences"),
    )


def _record(payload: RecordPayload) -> RunRecord:
    stored_line_count = payload["output_line_count"]
    output_lines = payload["output_lines"]
    return RunRecord(
        run_id=payload["run_id"],
        started_at=payload["started_at"],
        finished_at=payload["finished_at"],
        project_tag=payload["project_tag"],
        project_path=payload["project_path"],
        sequence=payload["sequence"],
        selected_analyzers=tuple(payload["selected_analyzers"]),
        cancelled=payload["cancelled"],
        targets=tuple(_target_record(target) for target in payload["targets"]),
        project_analyzers=tuple(_analyzer_record(analyzer) for analyzer in payload["project_analyzers"]),
        output_lines=tuple(output_lines),
        # A record written before the count existed reports the lines it kept.
        output_line_count=stored_line_count if stored_line_count is not None else len(output_lines),
        truncated=payload["truncated"],
        truncation_note=payload["truncation_note"],
        status=payload["status"],
        failures=tuple(_failure_record(failure) for failure in payload["failures"]),
        failure_message=payload["failure_message"],
        reported_occurrence_count=payload["reported_occurrences"],
    )


@dataclass(frozen=True, slots=True)
class RunTimings:
    """Compact durations a later run can use to estimate its own cost.

    The values are milliseconds. Load and analysis totals are kept apart so an
    estimate can tell time spent loading a target from time spent analyzing it.
    Per-analyzer values are the median across the targets that ran that key.
    Older sidecars carry no block; then every value stays empty.
    """

    total_duration_ms: float | None = None
    target_load_ms: NamedTimings = field(default_factory=NamedTimings)
    target_total_ms: NamedTimings = field(default_factory=NamedTimings)
    analyzer_ms: NamedTimings = field(default_factory=NamedTimings)
    project_analyzer_ms: NamedTimings = field(default_factory=NamedTimings)
    selected_analyzers: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return (
            self.total_duration_ms is None
            and not len(self.target_load_ms)
            and not len(self.target_total_ms)
            and not len(self.analyzer_ms)
            and not len(self.project_analyzer_ms)
            and not self.selected_analyzers
        )

    @classmethod
    def from_record(cls, record: RunRecord) -> RunTimings:
        """Summarize the durations a completed record already carries."""
        target_load: dict[str, float] = {}
        target_totals: dict[str, float] = {}
        analyzer_durations: dict[str, list[float]] = {}
        project_analyzer_durations: dict[str, list[float]] = {}
        for target in record.targets:
            if target.load_duration_ms is not None:
                target_load[target.target_name] = target.load_duration_ms
            durations = [analyzer.duration_ms for analyzer in target.analyzers if analyzer.duration_ms is not None]
            if durations:
                target_totals[target.target_name] = sum(durations)
            for analyzer in target.analyzers:
                if analyzer.duration_ms is not None:
                    analyzer_durations.setdefault(analyzer.key, []).append(analyzer.duration_ms)
        for analyzer in record.project_analyzers:
            if analyzer.duration_ms is not None:
                project_analyzer_durations.setdefault(analyzer.key, []).append(analyzer.duration_ms)
        return cls(
            total_duration_ms=_record_total_duration_ms(record.started_at, record.finished_at),
            target_load_ms=NamedTimings.of(target_load),
            target_total_ms=NamedTimings.of(target_totals),
            analyzer_ms=NamedTimings.of(
                {key: float(statistics.median(values)) for key, values in analyzer_durations.items()}
            ),
            project_analyzer_ms=NamedTimings.of(
                {key: float(statistics.median(values)) for key, values in project_analyzer_durations.items()}
            ),
            selected_analyzers=record.selected_analyzers,
        )

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {}
        if self.total_duration_ms is not None:
            payload["total_duration_ms"] = self.total_duration_ms
        if len(self.target_load_ms):
            payload["target_load_ms"] = _json_timings(self.target_load_ms)
        if len(self.target_total_ms):
            payload["target_total_ms"] = _json_timings(self.target_total_ms)
        if len(self.analyzer_ms):
            payload["analyzer_ms"] = _json_timings(self.analyzer_ms)
        if len(self.project_analyzer_ms):
            payload["project_analyzer_ms"] = _json_timings(self.project_analyzer_ms)
        if self.selected_analyzers:
            payload["selected_analyzers"] = list(self.selected_analyzers)
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunTimings:
        return cls(
            total_duration_ms=_optional_float_field(payload, "total_duration_ms"),
            target_load_ms=_named_timings(payload.get("target_load_ms")),
            target_total_ms=_named_timings(payload.get("target_total_ms")),
            analyzer_ms=_named_timings(payload.get("analyzer_ms")),
            project_analyzer_ms=_named_timings(payload.get("project_analyzer_ms")),
            selected_analyzers=tuple(_text_sequence(payload.get("selected_analyzers"))),
        )


def _record_total_duration_ms(started_at: str, finished_at: str) -> float | None:
    """The wall-clock duration between two stored timestamps, or ``None``."""
    try:
        started = datetime.fromisoformat(started_at)
        finished = datetime.fromisoformat(finished_at)
        return max(0.0, (finished - started).total_seconds() * 1000.0)
    except (TypeError, ValueError):
        return None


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


class SummaryPayload(TypedDict):
    """The stored shape of one run summary sidecar.

    ``occurrences`` is the reported issue count and ``issue_count`` remains its
    sidecar name for one release. ``finding_count`` collapses repeated identical
    issues; a sidecar written before it existed reports the raw count. The
    optional ``timings`` block carries reusable durations for later estimates.
    """

    run_id: str
    started_at: str
    finished_at: str
    project_tag: str
    target_count: int
    analyzer_count: int
    finding_count: int
    occurrences: int
    issue_count: int
    cancelled: bool
    project_path: str
    status: RunStatus
    failure_count: int
    truncated: bool
    sequence: int
    reported_occurrences: int | None
    timings: NotRequired[Mapping[str, JsonValue]]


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
    #: Reusable durations; a sidecar written before the block existed is empty.
    timings: RunTimings = field(default_factory=RunTimings)
    #: Write order, independent of the wall clock. Zero means a sidecar written
    #: before the field existed; listings fall back to the run-id timestamp.
    sequence: int = 0
    #: Every issue reported before the record cap dropped findings. ``None``
    #: means the stored findings are complete.
    reported_occurrence_count: int | None = None

    @property
    def reported_occurrences(self) -> int:
        """The occurrence count before record truncation dropped findings."""
        if self.reported_occurrence_count is None:
            return self.issue_count
        return self.reported_occurrence_count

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
            timings=RunTimings.from_record(record),
            sequence=record.sequence,
            reported_occurrence_count=record.reported_occurrence_count,
        )

    def to_dict(self) -> JsonObject:
        payload: JsonObject = {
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
            "sequence": self.sequence,
            "reported_occurrences": self.reported_occurrence_count,
        }
        if not self.timings.is_empty:
            payload["timings"] = self.timings.to_dict()
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> RunSummary:
        return _summary(_decode_summary_payload(payload))


def _decode_summary_payload(payload: Mapping[str, JsonValue]) -> SummaryPayload:
    occurrences = _int_field(payload, "occurrences") if "occurrences" in payload else _int_field(payload, "issue_count")
    timings = _mapping_field(payload.get("timings"))
    summary: SummaryPayload = {
        "run_id": _text_field(payload, "run_id"),
        "started_at": _text_field(payload, "started_at"),
        "finished_at": _text_field(payload, "finished_at"),
        "project_tag": _text_field(payload, "project_tag"),
        "target_count": _int_field(payload, "target_count"),
        "analyzer_count": _int_field(payload, "analyzer_count"),
        # A payload with no collapsed count predates it; the raw count is the
        # best available answer until the record beside it is read again.
        "finding_count": _int_field(payload, "finding_count") if "finding_count" in payload else occurrences,
        "occurrences": occurrences,
        "issue_count": occurrences,
        "cancelled": _bool_field(payload, "cancelled"),
        # Older records and sidecars predate the field; an empty path means unknown.
        "project_path": _text_field(payload, "project_path"),
        # Sidecars written before failure visibility existed describe a completed run.
        "status": _status_field(payload, "status"),
        "failure_count": _int_field(payload, "failure_count"),
        "truncated": _bool_field(payload, "truncated"),
        "sequence": _int_field(payload, "sequence"),
        "reported_occurrences": _optional_int_field(payload, "reported_occurrences"),
    }
    if timings is not None:
        summary["timings"] = timings
    return summary


def _summary(payload: SummaryPayload) -> RunSummary:
    return RunSummary(
        run_id=payload["run_id"],
        started_at=payload["started_at"],
        finished_at=payload["finished_at"],
        project_tag=payload["project_tag"],
        target_count=payload["target_count"],
        analyzer_count=payload["analyzer_count"],
        issue_count=payload["occurrences"],
        cancelled=payload["cancelled"],
        project_path=payload["project_path"],
        status=payload["status"],
        failure_count=payload["failure_count"],
        truncated=payload["truncated"],
        finding_count=payload["finding_count"],
        # A sidecar written before the timing block existed decodes to no history.
        timings=RunTimings.from_dict(payload["timings"]) if "timings" in payload else RunTimings(),
        sequence=payload["sequence"],
        reported_occurrence_count=payload["reported_occurrences"],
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
    "RunTimings",
    "SkippedRun",
]
