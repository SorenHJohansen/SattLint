"""Unit contracts for pipeline instrumentation and measurement values."""

from __future__ import annotations

import pytest

from sattlint.core.instrumentation import (
    Instrumentation,
    ScanCounters,
    StageTimer,
    instrumentation_session,
    record_counter_stage_timings,
    record_entry_stated,
    record_file_hashed,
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


class _FakeParserLoadStats:
    def __init__(self, *, decode_seconds: float = 0.25, freeze_seconds: float = -0.5) -> None:
        self.root_listings = 4
        self.files_stat_ed = 11
        self.sidecar_reads = 3
        self.bytes_hashed = 4096
        self.ast_hits = 7
        self.ast_misses = 2
        self.ast_saves = 4
        self.lookup_hits = 5
        self.lookup_misses = 3
        self.decode_seconds = decode_seconds
        self.freeze_seconds = freeze_seconds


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
        ast_cache_saves=6,
        parser_lookup_hits=9,
        parser_lookup_misses=10,
        ast_decode_ms=1.23456,
        ast_freeze_ms=-2.0,
        parser_cache_enabled=True,
        parser_cache_disabled_reason=None,
    )
    counters.add_parser_counters(delta)
    counters.add_parser_counters(ParserCounterDelta(parser_cache_enabled=None, ast_cache_hits=1))
    counters.add_parser_counters(ParserCounterDelta(parser_cache_enabled=False, parser_cache_disabled_reason="privacy"))

    snapshot = counters.snapshot()

    assert snapshot.files_hashed == 2
    assert snapshot.bytes_hashed == 8
    assert snapshot.entries_stated == 3
    assert snapshot.root_listings == 4
    assert snapshot.sidecar_reads == 5
    assert snapshot.report_probes == 6
    assert snapshot.ast_cache_hits == 8
    assert snapshot.ast_cache_misses == 8
    assert snapshot.ast_cache_saves == 6
    assert snapshot.parser_lookup_hits == 9
    assert snapshot.parser_lookup_misses == 10
    assert snapshot.ast_decode_ms == 1.235
    assert snapshot.ast_freeze_ms == 0.0
    assert snapshot.parser_cache_enabled is False
    assert snapshot.parser_cache_disabled_reason == "privacy"
    assert snapshot.to_dict()["files_hashed"] == 2
    assert snapshot.to_dict()["ast_cache_saves"] == 6
    assert snapshot.to_dict()["parser_cache_disabled_reason"] == "privacy"


def test_parser_load_stats_feed_parser_counters_and_ast_durations() -> None:
    with instrumentation_session() as instrumentation:
        record_parser_load_stats(_FakeParserLoadStats(), cache_enabled=True)

    snapshot = instrumentation.counters.snapshot()
    assert snapshot.bytes_hashed == 4096
    assert snapshot.entries_stated == 11
    assert snapshot.root_listings == 4
    assert snapshot.sidecar_reads == 3
    assert snapshot.ast_cache_hits == 7
    assert snapshot.ast_cache_misses == 2
    assert snapshot.ast_cache_saves == 4
    assert snapshot.parser_lookup_hits == 5
    assert snapshot.parser_lookup_misses == 3
    assert snapshot.ast_decode_ms == 250.0
    assert snapshot.ast_freeze_ms == 0.0
    assert snapshot.parser_cache_enabled is True
    assert snapshot.parser_cache_disabled_reason is None


def test_helpers_are_noops_without_an_active_session() -> None:
    record_file_hashed(1)
    record_entry_stated()
    record_root_listing()
    record_sidecar_read()
    record_report_probe()
    record_parser_load_stats(_FakeParserLoadStats())
    record_counter_stage_timings()
    with track_stage(PipelineStage.LOAD):
        pass


def test_instrumentation_session_records_stages_and_counter_stage_totals() -> None:
    with instrumentation_session() as instrumentation:
        assert isinstance(instrumentation, Instrumentation)
        with track_stage(PipelineStage.LOAD):
            record_parser_load_stats(_FakeParserLoadStats(decode_seconds=0.004, freeze_seconds=0.006))
        record_counter_stage_timings()
        snapshot = instrumentation.snapshot()
        elapsed = instrumentation.elapsed_ms

    assert snapshot is not None
    assert isinstance(snapshot, MeasurementSnapshot)
    stages = snapshot.stage_timings.to_dict()
    assert set(stages) == {"load", "ast_cache_decode", "ast_cache_freeze"}
    assert stages["ast_cache_decode"] == 4.0
    assert stages["ast_cache_freeze"] == 6.0
    assert snapshot.counters.ast_decode_ms == 4.0
    assert snapshot.counters.ast_freeze_ms == 6.0
    assert elapsed >= 0.0
    payload = snapshot.to_payload()
    assert set(payload) == {"stage_timings_ms", "counters"}
    assert MeasurementSnapshot().to_payload()["counters"] == CounterSnapshot().to_dict()


def test_counter_stage_timings_record_only_new_parser_durations() -> None:
    with instrumentation_session() as instrumentation:
        record_parser_load_stats(_FakeParserLoadStats(decode_seconds=0.004, freeze_seconds=0.002))
        record_counter_stage_timings()
        record_parser_load_stats(_FakeParserLoadStats(decode_seconds=0.0015, freeze_seconds=0.0))
        record_counter_stage_timings()
        record_counter_stage_timings()
        stages = instrumentation.snapshot().stage_timings.to_dict()

    assert stages["ast_cache_decode"] == 5.5
    assert stages["ast_cache_freeze"] == 2.0


def test_nested_sessions_record_shared_events_and_custom_timers() -> None:
    outer_stages = StageTimer()
    outer_counters = ScanCounters()
    with instrumentation_session(stages=outer_stages, counters=outer_counters) as outer:
        with instrumentation_session() as inner:
            assert outer is not inner
            with track_stage(PipelineStage.QUERY):
                record_file_hashed(5)
                record_entry_stated()
                record_root_listing()
                record_sidecar_read()
                record_report_probe()
            record_counter_stage_timings()
            inner_snapshot = inner.snapshot()
        outer_snapshot = outer.snapshot()

    assert "query" in outer_snapshot.stage_timings.to_dict()
    assert "query" in inner_snapshot.stage_timings.to_dict()
    assert outer_snapshot.counters.files_hashed == 1
    assert inner_snapshot.counters.files_hashed == 1
    assert inner_snapshot.counters.bytes_hashed == 5
    assert inner_snapshot.counters.entries_stated == 1
    assert inner_snapshot.counters.root_listings == 1
    assert inner_snapshot.counters.sidecar_reads == 1
    assert inner_snapshot.counters.report_probes == 1
