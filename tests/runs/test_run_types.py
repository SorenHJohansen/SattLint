"""Decoding and validation of stored run-history records and summaries."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from sattlint.core.timings import NamedTimings, PhaseTiming
from sattlint.findings.analysis import AnalysisFinding
from sattlint.runs import (
    RunAnalyzerRecord,
    RunFailure,
    RunModuleRecord,
    RunRecord,
    RunSummary,
    RunTargetRecord,
    RunTimings,
)
from sattlint.types import JsonValue


def _record() -> RunRecord:
    return RunRecord(
        run_id="run-1",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
    )


def _record_payload() -> dict[str, JsonValue]:
    return dict(_record().to_dict())


def _summary_payload() -> dict[str, JsonValue]:
    return dict(
        RunSummary(
            run_id="run-1",
            started_at="2026-09-06T10:00:00Z",
            finished_at="2026-09-06T10:05:00Z",
            project_tag="Demo",
            target_count=0,
            analyzer_count=0,
            issue_count=0,
            cancelled=False,
        ).to_dict()
    )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("run_id", 5, "run field 'run_id' must be a string"),
        ("cancelled", "yes", "run field 'cancelled' must be a boolean"),
        ("output_line_count", "many", "run field 'output_line_count' must be an integer or null"),
        ("selected_analyzers", "variables", "run field must be a list of strings"),
        ("selected_analyzers", ["variables", 5], "run field must be a list of strings"),
    ],
)
def test_a_corrupt_record_field_rejects_the_record(field: str, value: JsonValue, message: str) -> None:
    payload = _record_payload()
    payload[field] = value

    with pytest.raises(ValueError, match=re.escape(message)):
        RunRecord.from_dict(payload)


def test_a_corrupt_analyzer_duration_rejects_the_record() -> None:
    payload = _record_payload()
    payload["targets"] = [
        {
            "target_name": "Demo",
            "analyzers": [
                {"key": "variables", "name": "Variable issues", "status": "completed", "duration_ms": "fast"}
            ],
        }
    ]

    with pytest.raises(ValueError, match=re.escape("run field 'duration_ms' must be a number or null")):
        RunRecord.from_dict(payload)


def test_a_corrupt_summary_count_rejects_the_summary() -> None:
    payload = _summary_payload()
    payload["target_count"] = "many"

    with pytest.raises(ValueError, match=re.escape("run field 'target_count' must be an integer")):
        RunSummary.from_dict(payload)


def test_unusable_phase_timings_are_dropped_and_numbers_kept() -> None:
    payload = _record_payload()
    payload["targets"] = [
        {
            "target_name": "Demo",
            "analyzers": [
                {
                    "key": "variables",
                    "name": "Variable issues",
                    "status": "completed",
                    "phase_timings_ms": [
                        {"phase": "scan", "duration_ms": 4.5},
                        {"phase": "", "duration_ms": 1.0},
                        {"phase": "report", "duration_ms": "slow"},
                        {"duration_ms": 2.0},
                        {"phase": "finalize", "duration_ms": 3},
                    ],
                }
            ],
        }
    ]

    restored = RunRecord.from_dict(payload)

    assert restored.targets[0].analyzers[0].phase_timings_ms == (
        PhaseTiming(phase="scan", duration_ms=4.5),
        PhaseTiming(phase="finalize", duration_ms=3.0),
    )


def test_non_numeric_stage_timings_are_dropped() -> None:
    payload = _record_payload()
    payload["targets"] = [
        {
            "target_name": "Demo",
            "stage_timings_ms": {"load": 1.5, "bad": "slow"},
            "graphics_timings_ms": {"correlate": 2},
            "analyzers": [],
        }
    ]

    restored = RunRecord.from_dict(payload)

    assert restored.targets[0].stage_timings_ms == {"load": 1.5}
    assert restored.targets[0].graphics_timings_ms == {"correlate": 2.0}


def test_only_a_failed_analyzer_keeps_its_summary() -> None:
    failed = RunAnalyzerRecord(key="variables", name="Variable issues", status="failed", summary="engine error")
    completed = RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", summary="ignored")

    assert failed.to_dict().get("summary") == "engine error"
    assert "summary" not in completed.to_dict()


def test_module_records_round_trip_their_children() -> None:
    module = RunModuleRecord(
        name="Demo",
        kind="SingleModule",
        moduletype_name="DemoType",
        children=(RunModuleRecord(name="Step", kind="FrameModule"),),
    )

    payload = module.to_dict()

    assert payload == {
        "name": "Demo",
        "kind": "SingleModule",
        "moduletype_name": "DemoType",
        "children": [{"name": "Step", "kind": "FrameModule", "moduletype_name": None, "children": []}],
    }
    assert RunModuleRecord.from_dict(payload) == module


def test_a_target_record_reads_a_legacy_module_tree() -> None:
    payload: dict[str, JsonValue] = {
        "target_name": "Demo",
        "is_library": True,
        "analyzers": [],
        "module": {"name": "Demo", "kind": "SingleModule", "moduletype_name": None, "children": []},
        "stage_timings_ms": {"load_or_parse": 1.0},
        "load_duration_ms": 12.5,
    }

    target = RunTargetRecord.from_dict(payload)

    assert target.is_library is True
    assert target.module == RunModuleRecord(name="Demo", kind="SingleModule")
    assert target.stage_timings_ms == {"load_or_parse": 1.0}
    assert target.load_duration_ms == 12.5


def test_a_failure_record_round_trips_through_its_payload() -> None:
    failure = RunFailure(
        kind="analyzer",
        message="engine error",
        target="Demo",
        analyzer="variables",
        path="programs/Demo.s",
        line=3,
        column=7,
    )

    assert RunFailure.from_dict(failure.to_dict()) == failure


def test_a_cancelled_record_reports_the_cancelled_status() -> None:
    record = replace(_record(), cancelled=True)

    assert record.status == "ok"
    assert record.effective_status == "cancelled"
    assert RunSummary.from_record(record).status == "cancelled"


def test_project_analyzer_findings_collapse_into_one_identity() -> None:
    finding = AnalysisFinding(kind="unused", message="declared but never read", module_path=("Demo",))
    record = replace(
        _record(),
        project_analyzers=(
            RunAnalyzerRecord(
                key="variables",
                name="Variable issues",
                status="completed",
                findings=(finding, finding),
            ),
        ),
    )

    assert record.occurrence_count == 2
    assert record.finding_count == 1
    assert record.issue_count == 2


def test_run_timings_summarize_the_durations_a_record_carries() -> None:
    def analyzer(key: str, duration_ms: float) -> RunAnalyzerRecord:
        return RunAnalyzerRecord(key=key, name=key, status="completed", duration_ms=duration_ms)

    record = replace(
        _record(),
        selected_analyzers=("variables", "timing"),
        targets=(
            RunTargetRecord(
                target_name="TargetA",
                load_duration_ms=100.0,
                analyzers=(analyzer("variables", 100.0), analyzer("timing", 250.0)),
            ),
            RunTargetRecord(
                target_name="TargetB",
                load_duration_ms=300.0,
                analyzers=(analyzer("variables", 300.0),),
            ),
        ),
        project_analyzers=(analyzer("variables", 500.0),),
    )

    timings = RunTimings.from_record(record)

    assert timings.total_duration_ms == 300_000.0
    assert timings.target_load_ms == {"TargetA": 100.0, "TargetB": 300.0}
    assert timings.target_total_ms == {"TargetA": 350.0, "TargetB": 300.0}
    # The per-key value is the median across the targets that ran the key.
    assert timings.analyzer_ms == {"variables": 200.0, "timing": 250.0}
    assert timings.project_analyzer_ms == {"variables": 500.0}
    assert timings.selected_analyzers == ("variables", "timing")
    assert RunSummary.from_record(record).timings == timings


def test_run_timings_ignore_unparseable_timestamps_and_empty_durations() -> None:
    timings = RunTimings.from_record(replace(_record(), started_at="not a timestamp"))

    assert timings.total_duration_ms is None
    assert timings.is_empty is True
    assert timings.selected_analyzers == ()


def test_run_timings_ignore_mixed_naive_and_aware_timestamps() -> None:
    timings = RunTimings.from_record(
        replace(
            _record(),
            started_at="2026-09-06T10:00:00",
            finished_at="2026-09-06T10:05:00Z",
        )
    )

    assert timings.total_duration_ms is None


def test_a_timings_block_omits_the_values_it_does_not_carry() -> None:
    timings = RunTimings(target_load_ms=NamedTimings.of({"TargetA": 125.0}))

    assert timings.to_dict() == {"target_load_ms": {"TargetA": 125.0}}
    assert RunTimings().to_dict() == {}
    assert RunTimings().is_empty is True


def test_a_timings_block_keeps_project_analyzer_durations_separate() -> None:
    timings = RunTimings(project_analyzer_ms=NamedTimings.of({"slow": 500.0}))

    assert timings.to_dict() == {"project_analyzer_ms": {"slow": 500.0}}
    assert RunTimings.from_dict(timings.to_dict()) == timings
