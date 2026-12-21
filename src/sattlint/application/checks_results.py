"""Result records for the application checks pipeline."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

from ..core.timings import NamedTimings, PhaseTiming, TimingBottleneck
from ..models.load_diagnostics import SuppressedParserDiagnostic
from ..models.measurements import CounterSnapshot
from ..project.support import LoadFailureDetail, LoadFailureKind
from ..runs import RunModuleRecord, RunRecord
from .findings import AnalysisFinding

#: How much of an analyzer's human-readable report the run emits.
#:
#: ``full`` writes the entire report body, ``summary`` writes one line per
#: analyzer with its finding count, and ``none`` writes no analyzer body at all.
#: Headers, warnings, failures, and the self-check output are always emitted.
ReportDetail = Literal["full", "summary", "none"]

__all__ = [
    "AnalyzerFailure",
    "ChecksAnalyzerResult",
    "ChecksRunResult",
    "ChecksTargetResult",
    "LoadFailureLog",
    "ReportDetail",
    "TargetCompleteness",
    "TargetLoadFailure",
    "build_run_result",
]


@dataclass(frozen=True, slots=True)
class ChecksAnalyzerResult:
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


@dataclass(frozen=True, slots=True)
class ChecksTargetResult:
    target_name: str
    is_library: bool
    analyzers: tuple[ChecksAnalyzerResult, ...]
    stage_timings_ms: NamedTimings | None = None
    graphics_timings_ms: NamedTimings | None = None
    analyzer_bottleneck: TimingBottleneck | None = None
    analyzer_phase_bottleneck: TimingBottleneck | None = None
    shared_artifact_profile: str | None = None
    is_pseudo: bool = False
    module: RunModuleRecord | None = None
    load_duration_ms: float | None = None
    counters: CounterSnapshot | None = None


@dataclass(frozen=True, slots=True)
class TargetLoadFailure:
    target_name: str
    message: str
    kind: LoadFailureKind = "load"
    path: str | None = None
    line: int | None = None
    column: int | None = None


@dataclass(frozen=True, slots=True)
class AnalyzerFailure:
    analyzer_name: str
    target_name: str
    message: str


def _empty_diagnostic_counts() -> dict[str, int]:
    return {}


def _empty_suppressed_details() -> tuple[SuppressedParserDiagnostic, ...]:
    return ()


@dataclass(frozen=True, slots=True)
class TargetCompleteness:
    """What a target's parser load reported that the analyzers never saw.

    ``suppressed_diagnostics`` counts, per parser diagnostic name, the reports
    SattLint accepted instead of failing the load. ``suppressed_diagnostic_details``
    keeps their sites for the opt-in parser-diagnostics report.
    ``unavailable_libraries`` names dependencies the graph could not resolve.
    Both are empty for a target the parser fully understood.
    """

    target_name: str
    suppressed_diagnostics: dict[str, int] = field(default_factory=_empty_diagnostic_counts)
    unavailable_libraries: tuple[str, ...] = ()
    #: True when the target's analyzer reports came from the analysis cache, so
    #: this run did not parse the target again and the counts may be absent.
    from_cache: bool = False
    suppressed_diagnostic_details: tuple[SuppressedParserDiagnostic, ...] = field(
        default_factory=_empty_suppressed_details
    )


@dataclass(frozen=True, slots=True)
class ChecksRunResult:
    output_lines: tuple[str, ...]
    targets: tuple[ChecksTargetResult, ...] = ()
    selected_analyzers: tuple[str, ...] = ()
    cancelled: bool = False
    run_id: str | None = None
    failures: tuple[TargetLoadFailure, ...] = ()
    #: Total failed targets when the stored failure list was capped for output.
    #: ``None`` means the list is complete.
    failed_target_count: int | None = None
    #: Per-target load completeness, in target order. Targets that never loaded
    #: have no entry; they are already in ``failures``.
    completeness: tuple[TargetCompleteness, ...] = ()
    #: The record a persisted run already wrote, reused by callers that need
    #: the same record for filtering or reporting without building it twice.
    stored_record: RunRecord | None = field(default=None, repr=False, compare=False)

    @property
    def total_failed_targets(self) -> int:
        """The true failed-target count, even when ``failures`` was truncated."""
        if self.failed_target_count is None:
            return len(self.failures)
        return max(self.failed_target_count, len(self.failures))

    @property
    def analyzer_failures(self) -> tuple[AnalyzerFailure, ...]:
        """Analyzers that raised during this run, across loaded targets and per-run analyzers."""
        return tuple(
            AnalyzerFailure(
                analyzer_name=analyzer.name,
                target_name=target.target_name,
                message=analyzer.summary or "Analyzer failed without a message.",
            )
            for target in self.targets
            for analyzer in target.analyzers
            if analyzer.status == "failed"
        )


@dataclass(slots=True)
class LoadFailureLog:
    """Collects target load failures while a run is streaming."""

    entries: list[TargetLoadFailure] = field(default_factory=list[TargetLoadFailure])

    def record(self, target_name: str, detail: LoadFailureDetail) -> None:
        self.entries.append(
            TargetLoadFailure(
                target_name=target_name,
                message=detail.message,
                kind=detail.kind,
                path=detail.path,
                line=detail.line,
                column=detail.column,
            )
        )

    def snapshot(self) -> tuple[TargetLoadFailure, ...]:
        return tuple(self.entries)


def build_run_result(
    *,
    output_lines: Iterable[str],
    targets: Iterable[ChecksTargetResult],
    selected_analyzers: tuple[str, ...],
    cancelled: bool = False,
    failures: tuple[TargetLoadFailure, ...] = (),
    completeness: tuple[TargetCompleteness, ...] = (),
) -> ChecksRunResult:
    return ChecksRunResult(
        output_lines=tuple(output_lines),
        targets=tuple(targets),
        selected_analyzers=selected_analyzers,
        cancelled=cancelled,
        failures=failures,
        completeness=completeness,
    )
