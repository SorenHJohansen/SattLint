"""Runtime collection of pipeline stage timings and scan counters.

Collection is opt-in through context managers. Instrumentation helpers are
no-ops when no session is active, so ordinary runs pay no measurement overhead
beyond one context lookup. Nested collectors all receive the same events, which
lets a loader retain one load's counters while an enclosing inspect or review
operation observes the whole operation. All collectors are in-process and
scoped to one thread or async context.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Protocol

from ..models.measurements import (
    CounterSnapshot,
    MeasurementSnapshot,
    ParserCounterDelta,
    PipelineStage,
    StageDuration,
    StageTimings,
)

__all__ = [
    "Instrumentation",
    "ParserCacheInfoSource",
    "ParserLoadStatsSource",
    "PipelineStage",
    "ScanCounters",
    "StageTimer",
    "capture_counters",
    "current_instrumentation",
    "instrumentation_session",
    "record_ast_decode_ms",
    "record_ast_freeze_ms",
    "record_counter_stage_timings",
    "record_entry_stated",
    "record_file_hashed",
    "record_parser_cache_counters",
    "record_parser_cache_info",
    "record_parser_load_stats",
    "record_report_probe",
    "record_root_listing",
    "record_sidecar_read",
    "track_stage",
]


class ParserCacheInfoSource(Protocol):
    """The cache fields a parser load exposes for SattLint counters."""

    @property
    def enabled(self) -> bool: ...

    @property
    def ast_hits(self) -> int: ...

    @property
    def ast_misses(self) -> int: ...

    @property
    def lookup_hits(self) -> int: ...

    @property
    def lookup_misses(self) -> int: ...


class ParserLoadStatsSource(Protocol):
    """The parser load counters SattLint adds to its own measurements."""

    @property
    def root_listings(self) -> int: ...

    @property
    def files_stat_ed(self) -> int: ...

    @property
    def sidecar_reads(self) -> int: ...

    @property
    def bytes_hashed(self) -> int: ...

    @property
    def ast_hits(self) -> int: ...

    @property
    def ast_misses(self) -> int: ...

    @property
    def lookup_hits(self) -> int: ...

    @property
    def lookup_misses(self) -> int: ...

    @property
    def decode_seconds(self) -> float: ...

    @property
    def freeze_seconds(self) -> float: ...


@dataclass(slots=True)
class ScanCounters:
    """Mutable counters for files, scans, caches, and parser activity."""

    files_hashed: int = 0
    bytes_hashed: int = 0
    entries_stated: int = 0
    root_listings: int = 0
    sidecar_reads: int = 0
    report_probes: int = 0
    ast_cache_hits: int = 0
    ast_cache_misses: int = 0
    parser_lookup_hits: int = 0
    parser_lookup_misses: int = 0
    ast_decode_ms: float = 0.0
    ast_freeze_ms: float = 0.0
    parser_cache_enabled: bool | None = None

    def snapshot(self) -> CounterSnapshot:
        return CounterSnapshot(
            files_hashed=self.files_hashed,
            bytes_hashed=self.bytes_hashed,
            entries_stated=self.entries_stated,
            root_listings=self.root_listings,
            sidecar_reads=self.sidecar_reads,
            report_probes=self.report_probes,
            ast_cache_hits=self.ast_cache_hits,
            ast_cache_misses=self.ast_cache_misses,
            parser_lookup_hits=self.parser_lookup_hits,
            parser_lookup_misses=self.parser_lookup_misses,
            ast_decode_ms=round(self.ast_decode_ms, 3),
            ast_freeze_ms=round(self.ast_freeze_ms, 3),
            parser_cache_enabled=self.parser_cache_enabled,
        )

    def add_hashed_file(self, byte_count: int) -> None:
        self.files_hashed += 1
        self.bytes_hashed += max(byte_count, 0)

    def add_parser_counters(self, delta: ParserCounterDelta) -> None:
        self.files_hashed += max(delta.files_hashed, 0)
        self.bytes_hashed += max(delta.bytes_hashed, 0)
        self.entries_stated += max(delta.entries_stated, 0)
        self.root_listings += max(delta.root_listings, 0)
        self.sidecar_reads += max(delta.sidecar_reads, 0)
        self.report_probes += max(delta.report_probes, 0)
        self.ast_cache_hits += max(delta.ast_cache_hits, 0)
        self.ast_cache_misses += max(delta.ast_cache_misses, 0)
        self.parser_lookup_hits += max(delta.parser_lookup_hits, 0)
        self.parser_lookup_misses += max(delta.parser_lookup_misses, 0)
        self.ast_decode_ms += max(delta.ast_decode_ms, 0.0)
        self.ast_freeze_ms += max(delta.ast_freeze_ms, 0.0)
        if delta.parser_cache_enabled is not None:
            self.parser_cache_enabled = delta.parser_cache_enabled


class StageTimer:
    """Collects named pipeline stage durations in milliseconds."""

    def __init__(self) -> None:
        self._durations: list[tuple[PipelineStage, float]] = []

    @contextmanager
    def track(self, stage: PipelineStage) -> Generator[None]:
        started_at = perf_counter()
        try:
            yield
        finally:
            self.record(stage, (perf_counter() - started_at) * 1000.0)

    def record(self, stage: PipelineStage, duration_ms: float) -> None:
        self._durations.append((stage, round(max(duration_ms, 0.0), 3)))

    def finish(self) -> StageTimings:
        totals: dict[PipelineStage, float] = {}
        for stage, duration_ms in self._durations:
            totals[stage] = totals.get(stage, 0.0) + duration_ms
        return StageTimings(
            durations=tuple(StageDuration(stage=stage, duration_ms=round(total, 3)) for stage, total in totals.items())
        )


@dataclass(slots=True)
class Instrumentation:
    """One operation's stage timer and counters."""

    stages: StageTimer
    counters: ScanCounters
    started_at: float
    _decode_recorded_ms: float = 0.0
    _freeze_recorded_ms: float = 0.0

    @property
    def elapsed_ms(self) -> float:
        return round(max((perf_counter() - self.started_at) * 1000.0, 0.0), 3)

    def snapshot(self) -> MeasurementSnapshot:
        return MeasurementSnapshot(stage_timings=self.stages.finish(), counters=self.counters.snapshot())

    def record_parser_stage_deltas(self) -> None:
        """Record parser AST cache durations not yet added to the stage timer."""
        decode_ms = self.counters.ast_decode_ms
        freeze_ms = self.counters.ast_freeze_ms
        self.stages.record(
            PipelineStage.AST_CACHE_DECODE,
            max(decode_ms - self._decode_recorded_ms, 0.0),
        )
        self.stages.record(
            PipelineStage.AST_CACHE_FREEZE,
            max(freeze_ms - self._freeze_recorded_ms, 0.0),
        )
        self._decode_recorded_ms = decode_ms
        self._freeze_recorded_ms = freeze_ms


_COUNTER_STACK: ContextVar[tuple[ScanCounters, ...]] = ContextVar("sattlint_scan_counters", default=())
_ACTIVE_INSTRUMENTATIONS: ContextVar[tuple[Instrumentation, ...]] = ContextVar(
    "sattlint_instrumentation",
    default=(),
)


@contextmanager
def capture_counters(collector: ScanCounters | None = None) -> Generator[ScanCounters]:
    """Record scan events into *collector* and every enclosing collector."""
    resolved = ScanCounters() if collector is None else collector
    token = _COUNTER_STACK.set((*_COUNTER_STACK.get(), resolved))
    try:
        yield resolved
    finally:
        _COUNTER_STACK.reset(token)


@contextmanager
def instrumentation_session(
    *,
    counters: ScanCounters | None = None,
    stages: StageTimer | None = None,
) -> Generator[Instrumentation]:
    """Start one instrumentation scope with a stage timer and counters."""
    instrumentation = Instrumentation(
        stages=StageTimer() if stages is None else stages,
        counters=ScanCounters() if counters is None else counters,
        started_at=perf_counter(),
    )
    counter_token = _COUNTER_STACK.set((*_COUNTER_STACK.get(), instrumentation.counters))
    instrumentation_token = _ACTIVE_INSTRUMENTATIONS.set((*_ACTIVE_INSTRUMENTATIONS.get(), instrumentation))
    try:
        yield instrumentation
    finally:
        _ACTIVE_INSTRUMENTATIONS.reset(instrumentation_token)
        _COUNTER_STACK.reset(counter_token)


def current_instrumentation() -> Instrumentation | None:
    """The innermost active instrumentation scope, or ``None`` when not collecting."""
    active = _ACTIVE_INSTRUMENTATIONS.get()
    return None if not active else active[-1]


@contextmanager
def track_stage(stage: PipelineStage) -> Generator[None]:
    """Time *stage* in every active instrumentation scope, if any."""
    active = _ACTIVE_INSTRUMENTATIONS.get()
    if not active:
        yield
        return
    started_at = perf_counter()
    try:
        yield
    finally:
        duration_ms = (perf_counter() - started_at) * 1000.0
        for instrumentation in active:
            instrumentation.stages.record(stage, duration_ms)


def _active_collectors() -> tuple[ScanCounters, ...]:
    return _COUNTER_STACK.get()


def record_file_hashed(byte_count: int) -> None:
    for collector in _active_collectors():
        collector.add_hashed_file(byte_count)


def record_entry_stated() -> None:
    for collector in _active_collectors():
        collector.entries_stated += 1


def record_root_listing() -> None:
    for collector in _active_collectors():
        collector.root_listings += 1


def record_sidecar_read() -> None:
    for collector in _active_collectors():
        collector.sidecar_reads += 1


def record_report_probe() -> None:
    for collector in _active_collectors():
        collector.report_probes += 1


def record_ast_decode_ms(duration_ms: float) -> None:
    for collector in _active_collectors():
        collector.ast_decode_ms += max(duration_ms, 0.0)


def record_ast_freeze_ms(duration_ms: float) -> None:
    for collector in _active_collectors():
        collector.ast_freeze_ms += max(duration_ms, 0.0)


def record_parser_cache_counters(delta: ParserCounterDelta) -> None:
    """Attach parser-owned load-session counters to every active collector."""
    for collector in _active_collectors():
        collector.add_parser_counters(delta)


def record_parser_cache_info(info: ParserCacheInfoSource) -> None:
    """Attach the parser release's current cache counters."""
    record_parser_cache_counters(
        ParserCounterDelta(
            ast_cache_hits=info.ast_hits,
            ast_cache_misses=info.ast_misses,
            parser_lookup_hits=info.lookup_hits,
            parser_lookup_misses=info.lookup_misses,
            parser_cache_enabled=info.enabled,
        )
    )


def record_parser_load_stats(
    stats: ParserLoadStatsSource,
    *,
    cache_enabled: bool | None = None,
) -> None:
    """Attach one parser load's work counters and AST cache durations."""
    record_parser_cache_counters(
        ParserCounterDelta(
            bytes_hashed=stats.bytes_hashed,
            entries_stated=stats.files_stat_ed,
            root_listings=stats.root_listings,
            sidecar_reads=stats.sidecar_reads,
            ast_cache_hits=stats.ast_hits,
            ast_cache_misses=stats.ast_misses,
            parser_lookup_hits=stats.lookup_hits,
            parser_lookup_misses=stats.lookup_misses,
            ast_decode_ms=max(stats.decode_seconds, 0.0) * 1000.0,
            ast_freeze_ms=max(stats.freeze_seconds, 0.0) * 1000.0,
            parser_cache_enabled=cache_enabled,
        )
    )


def record_counter_stage_timings() -> None:
    """Move newly collected decode and freeze durations into active stage timers."""
    active = _ACTIVE_INSTRUMENTATIONS.get()
    if not active:
        return
    for instrumentation in active:
        instrumentation.record_parser_stage_deltas()
