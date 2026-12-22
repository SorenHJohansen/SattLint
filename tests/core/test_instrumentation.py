"""Unit contracts for pipeline instrumentation and measurement values."""

from __future__ import annotations

import pytest

from sattlint.core.instrumentation import (
    Instrumentation,
    ScanCounters,
    StageTimer,
    capture_counters,
    current_instrumentation,
    instrumentation_session,
    record_ast_decode_ms,
    record_ast_freeze_ms,
    record_counter_stage_timings,
    record_entry_stated,
    record_file_hashed,
    record_parser_cache_counters,
    record_parser_cache_info,
    record_parser_load_stats,
    record_report_probe,
    record_root_listing,
    record_sidecar_read,
    track_stage,
)
from sattlint.models.measurements import (
    CounterSnapshot,
    MeasurementSnapshot,
    ParserCounterDelta,
    PipelineStage,
    StageDuration,
    StageTimings,
)

pytestmark = pytest.mark.unit


class _FakeParserCacheInfo:
    def __init__(self) -> None:
        self.enabled = True
        self.ast_hits = 7
        self.ast_misses = 2
        self.lookup_hits = 5
        self.lookup_misses = 3


class _FakeParserLoadStats:
    def __init__(self) -> None:
        self.root_listings = 4
        self.files_stat_ed = 11
        self.sidecar_reads = 3
        self.bytes_hashed = 4096
        self.ast_hits = 7
        self.ast_misses = 2
        self.lookup_hits = 5
        self.lookup_misses = 3
        self.decode_seconds = 0.25
        self.freeze_seconds = -0.5


def test_stage_timings_merge_repeated_stages_and_report_missing_as_zero() -> None:
    timer = StageTimer()
    with timer.track(PipelineStage.LOAD):
        pass
    timer.record(PipelineStage.LOAD, 2.5)
    timer.record(PipelineStage.QUERY, -4.0)

    timings = timer.finish()

    assert bool(timings)
    assert timings.duration_ms(PipelineStage.QUERY) == 0.0
    assert timings.duration_ms(PipelineStage.DIFF) == 0.0
    assert set(timings.to_dict()) == {"load", "query"}
    assert timings.to_dict()["load"] >= 2.5
    assert StageDuration(stage=PipelineStage.DIFF, duration_ms=1.25).to_dict() == {
        "stage": "diff",
        "duration_ms": 1.25,
    }
    assert not StageTimings()


def test_counter_values_clamp_negative_inputs_and_round_durations() -> None:
    counters = ScanCounters()
    counters.add_hashed_file(-3)
    counters.add_hashed_file(8)
    delta = ParserCounterDelta(
        files_hashed=-1,
        bytes_hashed=-2,
        entries_stated=3,
        root_listings=4,
        sidecar_reads=5,
        report_probes=6,
        ast_cache_hits=7,
        ast_cache_misses=8,
        parser_lookup_hits=9,
        parser_lookup_misses=10,
        ast_decode_ms=1.23456,
        ast_freeze_ms=-2.0,
        parser_cache_enabled=True,
    )
    counters.add_parser_counters(delta)
    counters.add_parser_counters(ParserCounterDelta(parser_cache_enabled=None, ast_cache_hits=1))

    snapshot = counters.snapshot()

    assert snapshot.files_hashed == 2
    assert snapshot.bytes_hashed == 8
    assert snapshot.entries_stated == 3
    assert snapshot.root_listings == 4
    assert snapshot.sidecar_reads == 5
    assert snapshot.report_probes == 6
    assert snapshot.ast_cache_hits == 8
    assert snapshot.ast_cache_misses == 8
    assert snapshot.parser_lookup_hits == 9
    assert snapshot.parser_lookup_misses == 10
    assert snapshot.ast_decode_ms == 1.235
    assert snapshot.ast_freeze_ms == 0.0
    assert snapshot.parser_cache_enabled is True
    assert snapshot.to_dict()["files_hashed"] == 2
    assert ParserCounterDelta.from_counters(snapshot).as_mapping() == snapshot.to_dict()


def test_nested_collectors_receive_events_and_outer_collectors_see_load_events() -> None:
    outer = ScanCounters()
    with capture_counters(outer), capture_counters() as inner:
        record_file_hashed(12)
        record_entry_stated()
        record_root_listing()
        record_sidecar_read()
        record_report_probe()
        record_ast_decode_ms(3.5)
        record_ast_freeze_ms(-1.0)
        record_ast_freeze_ms(2.25)
        record_parser_cache_info(_FakeParserCacheInfo())

    assert outer.snapshot() == inner.snapshot()
    assert inner.files_hashed == 1
    assert inner.bytes_hashed == 12
    assert inner.entries_stated == 1
    assert inner.root_listings == 1
    assert inner.sidecar_reads == 1
    assert inner.report_probes == 1
    assert inner.ast_decode_ms == 3.5
    assert inner.ast_freeze_ms == 2.25
    assert inner.ast_cache_hits == 7
    assert inner.ast_cache_misses == 2
    assert inner.parser_lookup_hits == 5
    assert inner.parser_lookup_misses == 3
    assert inner.parser_cache_enabled is True


def test_parser_load_stats_feed_parser_counters_and_ast_durations() -> None:
    with capture_counters() as counters:
        record_parser_load_stats(_FakeParserLoadStats(), cache_enabled=True)

    snapshot = counters.snapshot()
    assert snapshot.bytes_hashed == 4096
    assert snapshot.entries_stated == 11
    assert snapshot.root_listings == 4
    assert snapshot.sidecar_reads == 3
    assert snapshot.ast_cache_hits == 7
    assert snapshot.ast_cache_misses == 2
    assert snapshot.parser_lookup_hits == 5
    assert snapshot.parser_lookup_misses == 3
    assert snapshot.ast_decode_ms == 250.0
    assert snapshot.ast_freeze_ms == 0.0
    assert snapshot.parser_cache_enabled is True


def test_helpers_are_noops_without_an_active_session() -> None:
    assert current_instrumentation() is None
    record_file_hashed(1)
    record_entry_stated()
    record_root_listing()
    record_sidecar_read()
    record_report_probe()
    record_ast_decode_ms(1.0)
    record_ast_freeze_ms(1.0)
    record_parser_cache_counters(ParserCounterDelta(ast_cache_hits=1))
    record_parser_cache_info(_FakeParserCacheInfo())
    record_parser_load_stats(_FakeParserLoadStats())
    record_parser_load_stats(_FakeParserLoadStats(), cache_enabled=False)
    record_counter_stage_timings()
    with track_stage(PipelineStage.LOAD):
        assert current_instrumentation() is None


def test_instrumentation_session_records_stages_and_counter_stage_totals() -> None:
    with instrumentation_session() as instrumentation:
        assert current_instrumentation() is instrumentation
        with track_stage(PipelineStage.LOAD):
            record_ast_decode_ms(4.0)
            record_ast_freeze_ms(6.0)
        record_counter_stage_timings()
        snapshot = instrumentation.snapshot()
        elapsed = instrumentation.elapsed_ms
        assert isinstance(instrumentation, Instrumentation)

    assert current_instrumentation() is None
    assert snapshot is not None
    assert isinstance(snapshot, MeasurementSnapshot)
    stages = snapshot.stage_timings.to_dict()
    assert set(stages) == {"load", "ast_cache_decode", "ast_cache_freeze"}
    assert stages["ast_cache_decode"] == 4.0
    assert stages["ast_cache_freeze"] == 6.0
    assert snapshot.counters.ast_decode_ms == 4.0
    assert elapsed >= 0.0
    payload = snapshot.to_payload()
    assert set(payload) == {"stage_timings_ms", "counters"}
    assert MeasurementSnapshot().to_payload()["counters"] == CounterSnapshot().to_dict()


def test_counter_stage_timings_record_only_new_parser_durations() -> None:
    with instrumentation_session() as instrumentation:
        record_ast_decode_ms(4.0)
        record_ast_freeze_ms(2.0)
        record_counter_stage_timings()
        record_ast_decode_ms(1.5)
        record_counter_stage_timings()
        record_counter_stage_timings()
        stages = instrumentation.snapshot().stage_timings.to_dict()

    assert stages["ast_cache_decode"] == 5.5
    assert stages["ast_cache_freeze"] == 2.0


def test_nested_sessions_record_shared_stage_events_and_custom_timers() -> None:
    outer_stages = StageTimer()
    inner_counters = ScanCounters()
    with instrumentation_session(stages=outer_stages) as outer:
        with instrumentation_session(counters=inner_counters) as inner:
            assert current_instrumentation() is inner
            with track_stage(PipelineStage.QUERY):
                record_file_hashed(5)
            record_counter_stage_timings()
        assert current_instrumentation() is outer
    assert outer is not inner
    assert "query" in outer.stages.finish().to_dict()
    assert "query" in inner.stages.finish().to_dict()
    assert outer.counters.files_hashed == 1
    assert inner.counters.files_hashed == 1
    assert inner_counters.snapshot().bytes_hashed == 5
    assert current_instrumentation() is None
