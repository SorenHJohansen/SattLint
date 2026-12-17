# pyright: reportPrivateUsage=false
"""Focused tests for run-history persistence."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import TypeIs

import pytest

from sattlint.cli._findings import flat_findings
from sattlint.core.timings import NamedTimings, PhaseTiming
from sattlint.findings.analysis import AnalysisFinding
from sattlint.runs import (
    RUN_RECORD_SCHEMA_VERSION,
    PruneReport,
    RunAnalyzerRecord,
    RunFailure,
    RunHistoryPolicy,
    RunModuleRecord,
    RunRecord,
    RunSummary,
    RunTargetRecord,
    RunTimings,
    delete_run,
    list_runs,
    load_run,
    load_run_acknowledgements,
    prune_runs,
    prune_unreadable_runs,
    run_history_policy,
    runs_dir_location,
    save_run,
    save_run_acknowledgements,
    save_run_for_history,
    scan_runs,
)
from sattlint.runs import io as runs_io
from sattlint.types import JsonValue


def _sample_record() -> RunRecord:
    return RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="RootProgram",
        selected_analyzers=("variables", "timing"),
        output_lines=("=== Target: RootProgram ===", "variables summary"),
        targets=(
            RunTargetRecord(
                target_name="RootProgram",
                is_library=False,
                module=RunModuleRecord(
                    name="RootProgram:BasePicture",
                    kind="SingleModule",
                    children=(RunModuleRecord(name="Idle", kind="FrameModule"),),
                ),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        issue_count=1,
                        findings=(
                            AnalysisFinding(
                                kind="unused",
                                message="declared but never read",
                                module_path=("RootProgram",),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )


def _sample_record_with_timings() -> RunRecord:
    return RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="RootProgram",
        selected_analyzers=("variables",),
        targets=(
            RunTargetRecord(
                target_name="RootProgram",
                is_library=False,
                load_duration_ms=812.5,
                stage_timings_ms=NamedTimings.of({"load_or_parse": 12.5, "validate": 3.0}),
                graphics_timings_ms=NamedTimings.of({"correlate-picture-display": 7.25}),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        duration_ms=9.5,
                        phase_timings_ms=(
                            PhaseTiming(phase="scan", duration_ms=4.5),
                            PhaseTiming(phase="report", duration_ms=2.0),
                        ),
                    ),
                ),
            ),
        ),
    )


def test_run_record_round_trips_through_dict() -> None:
    record = _sample_record()

    restored = RunRecord.from_dict(record.to_dict())

    assert restored.run_id == ""
    assert restored.project_tag == "RootProgram"
    assert restored.target_count == 1
    assert restored.analyzer_count == 1
    assert restored.issue_count == 1
    assert restored.occurrence_count == 1
    assert restored.finding_count == 1
    assert restored.targets[0].analyzers[0].findings[0].message == "declared but never read"
    # Session output text and the module tree stay in the live run; the selected
    # keys and the output line count remain part of the record.
    assert restored.selected_analyzers == ("variables", "timing")
    assert restored.output_lines == ()
    assert restored.output_line_count == 2
    assert restored.targets[0].analyzers[0].issue_count == 1
    assert restored.targets[0].module is None


def test_a_legacy_record_without_an_output_count_uses_its_lines() -> None:
    payload = _sample_record().to_dict()
    payload.pop("output_line_count")
    payload["output_lines"] = ["first", "second"]

    restored = RunRecord.from_dict(payload)

    assert restored.output_lines == ("first", "second")
    assert restored.output_line_count == 2


def test_save_and_load_run(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)

    assert record.run_id
    assert record.project_tag == "RootProgram"

    loaded = load_run(record.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.finished_at == "2026-09-06T10:05:00Z"
    assert loaded.targets[0].analyzers[0].key == "variables"
    # The module tree is rebuilt from finding module paths in the Results view.
    assert loaded.targets[0].module is None


def test_analyzer_report_kind_is_written_and_restored(tmp_path: Path) -> None:
    analyzer = RunAnalyzerRecord(
        key="variables",
        name="Variable issues",
        status="completed",
        report_kind="VariableReport",
    )
    stored = save_run(
        replace(_sample_record(), project_analyzers=(analyzer,)),
        runs_dir=tmp_path,
    )

    payload = json.loads((tmp_path / f"{stored.run_id}.json").read_text(encoding="utf-8"))
    assert payload["project_analyzers"][0]["report_kind"] == "VariableReport"

    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.project_analyzers[0].report_kind == "VariableReport"
    assert RunAnalyzerRecord.from_dict(analyzer.to_dict()) == analyzer


def test_run_stage_timings_are_not_stored_but_the_load_duration_is(tmp_path: Path) -> None:
    stored = save_run(_sample_record_with_timings(), runs_dir=tmp_path)

    loaded = load_run(stored.run_id, runs_dir=tmp_path)

    assert loaded is not None
    target = loaded.targets[0]
    assert target.load_duration_ms == 812.5
    assert target.stage_timings_ms is None
    assert target.graphics_timings_ms is None
    assert target.analyzers[0].phase_timings_ms == ()
    # The per-analyzer duration is a reported count, not a stage timing.
    assert target.analyzers[0].duration_ms == 9.5

    payload = json.loads((tmp_path / f"{stored.run_id}.json").read_text(encoding="utf-8"))
    target_payload = payload["targets"][0]
    assert target_payload["load_duration_ms"] == 812.5
    assert "stage_timings_ms" not in target_payload
    assert "graphics_timings_ms" not in target_payload
    assert "phase_timings_ms" not in target_payload["analyzers"][0]
    assert target_payload["analyzers"][0]["duration_ms"] == 9.5


def _object_list(value: JsonValue) -> TypeIs[list[JsonValue]]:
    return isinstance(value, list)


def _object_map(value: JsonValue) -> TypeIs[dict[str, JsonValue]]:
    return isinstance(value, dict)


def test_dict_shaped_timing_payload_from_older_records_still_loads() -> None:
    payload = _sample_record().to_dict()
    targets = payload["targets"]
    assert _object_list(targets)
    target_payload = targets[0]
    assert _object_map(target_payload)
    analyzers = target_payload["analyzers"]
    assert _object_list(analyzers)
    analyzer_payload = analyzers[0]
    assert _object_map(analyzer_payload)
    target_payload["stage_timings_ms"] = {"load_or_parse": 1.0}
    target_payload["graphics_timings_ms"] = None
    analyzer_payload["phase_timings_ms"] = [{"phase": "scan", "duration_ms": 2.5}]

    restored = RunRecord.from_dict(payload)

    assert restored.targets[0].stage_timings_ms == {"load_or_parse": 1.0}
    assert restored.targets[0].graphics_timings_ms is None
    assert restored.targets[0].analyzers[0].phase_timings_ms == (PhaseTiming(phase="scan", duration_ms=2.5),)


def test_list_runs_orders_newest_first(tmp_path: Path) -> None:
    save_run(_sample_record(), runs_dir=tmp_path)

    summaries = list_runs(runs_dir=tmp_path)
    assert len(summaries) == 1
    summary = summaries[0]
    assert isinstance(summary, RunSummary)
    assert summary.project_tag == "RootProgram"
    assert summary.target_count == 1
    assert summary.issue_count == 1


def test_run_summary_round_trips_through_dict() -> None:
    summary = RunSummary(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="t",
        target_count=2,
        analyzer_count=3,
        issue_count=4,
        cancelled=True,
        finding_count=2,
    )

    assert RunSummary.from_dict(summary.to_dict()) == summary


def test_run_summary_round_trips_its_reusable_timings() -> None:
    summary = RunSummary(
        run_id="r1",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:00:10Z",
        project_tag="RootProgram",
        target_count=1,
        analyzer_count=1,
        issue_count=0,
        cancelled=False,
        timings=RunTimings(
            total_duration_ms=10_000.0,
            target_load_ms=NamedTimings.of({"RootProgram": 250.0}),
            target_total_ms=NamedTimings.of({"RootProgram": 750.0}),
            analyzer_ms=NamedTimings.of({"variables": 750.0}),
            selected_analyzers=("variables",),
        ),
    )

    restored = RunSummary.from_dict(summary.to_dict())

    assert restored == summary
    assert restored.timings.total_duration_ms == 10_000.0
    assert restored.timings.target_load_ms == {"RootProgram": 250.0}
    assert restored.timings.target_total_ms == {"RootProgram": 750.0}
    assert restored.timings.analyzer_ms == {"variables": 750.0}
    assert restored.timings.selected_analyzers == ("variables",)


def test_an_old_summary_without_timings_decodes_to_an_empty_model() -> None:
    payload = dict(
        RunSummary(
            run_id="r1",
            started_at="2026-09-06T10:00:00Z",
            finished_at="2026-09-06T10:05:00Z",
            project_tag="RootProgram",
            target_count=0,
            analyzer_count=0,
            issue_count=0,
            cancelled=False,
        ).to_dict()
    )
    payload.pop("timings", None)

    restored = RunSummary.from_dict(payload)

    assert restored.timings.is_empty
    assert RunTimings.from_dict({}).is_empty


def test_a_summary_sidecar_carries_the_reusable_timings(tmp_path: Path) -> None:
    stored = save_run(_sample_record_with_timings(), runs_dir=tmp_path)

    payload = json.loads((tmp_path / f"{stored.run_id}.summary").read_text(encoding="utf-8"))
    timings = payload["timings"]
    assert timings["target_load_ms"] == {"RootProgram": 812.5}
    assert timings["target_total_ms"] == {"RootProgram": 9.5}
    assert timings["analyzer_ms"] == {"variables": 9.5}
    assert timings["selected_analyzers"] == ["variables"]
    assert timings["total_duration_ms"] == 300_000.0

    summaries = list_runs(runs_dir=tmp_path)
    assert summaries[0].timings.target_load_ms == {"RootProgram": 812.5}


def test_a_target_record_round_trips_its_load_duration() -> None:
    target = RunTargetRecord(target_name="RootProgram", load_duration_ms=125.5)

    restored = RunTargetRecord.from_dict(target.to_dict())

    assert restored.load_duration_ms == 125.5
    assert target.to_dict()["load_duration_ms"] == 125.5


def test_save_run_writes_summary_sidecar(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)

    summary_path = tmp_path / f"{record.run_id}.summary"
    assert summary_path.exists()
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert payload["run_id"] == record.run_id
    assert payload["finding_count"] == 1
    assert payload["occurrences"] == 1
    assert payload["issue_count"] == 1


def test_prune_does_not_count_a_failed_sidecar_backfill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = save_run(replace(_sample_record(), project_path="/work/demo.slproj"), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.summary").unlink()

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(runs_io, "_atomic_write_json", _fail)

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert report.backfilled == 0
    assert not (tmp_path / f"{record.run_id}.summary").exists()


def test_list_runs_trusts_a_valid_summary_sidecar(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.json").write_text("not json", encoding="utf-8")

    summaries = list_runs(runs_dir=tmp_path)

    # Listing reads the sidecar, not the record; the record is validated when
    # the run is opened.
    assert [summary.run_id for summary in summaries] == [record.run_id]


def test_prune_backfills_a_legacy_record_sidecar(tmp_path: Path) -> None:
    record = save_run(replace(_sample_record(), project_path="/work/demo.slproj"), runs_dir=tmp_path)
    summary_path = tmp_path / f"{record.run_id}.summary"
    summary_path.unlink()

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert report.backfilled == 1
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == RUN_RECORD_SCHEMA_VERSION
    assert payload["project_path"] == "/work/demo.slproj"
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [record.run_id]


def test_scan_runs_verify_parses_a_record_with_a_valid_sidecar(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.json").write_text("not json", encoding="utf-8")

    fast = scan_runs(runs_dir=tmp_path)
    verified = scan_runs(runs_dir=tmp_path, verify=True)

    assert [summary.run_id for summary in fast.summaries] == [record.run_id]
    assert fast.skipped == ()
    assert verified.summaries == ()
    assert [entry.run_id for entry in verified.skipped] == [record.run_id]
    assert verified.skipped[0].reason == "unreadable"


def test_prune_trusts_a_valid_sidecar_and_a_forced_prune_removes_a_damaged_record(
    tmp_path: Path,
) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    record_path = tmp_path / f"{record.run_id}.json"
    record_path.write_text("not json", encoding="utf-8")

    fast = prune_unreadable_runs(runs_dir=tmp_path)

    assert fast.unreadable == 0
    assert record_path.exists()

    forced = prune_unreadable_runs(runs_dir=tmp_path, force=True)

    assert forced.unreadable == 1
    assert not record_path.exists()


def test_list_runs_reads_a_versionless_legacy_sidecar_without_parsing_the_record(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.json").write_text("not json", encoding="utf-8")
    legacy_summary = {
        "run_id": record.run_id,
        "started_at": "2026-09-06T10:00:00Z",
        "finished_at": "2026-09-06T10:05:00Z",
        "project_tag": "RootProgram",
        "project_path": "",
        "target_count": 1,
        "analyzer_count": 1,
        "issue_count": 2,
        "cancelled": False,
    }
    (tmp_path / f"{record.run_id}.summary").write_text(json.dumps(legacy_summary), encoding="utf-8")

    summaries = list_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in summaries] == [record.run_id]
    assert summaries[0].issue_count == 2
    assert summaries[0].finding_count == 2


def test_a_versionless_sidecar_without_a_project_path_falls_back_to_the_record(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.json").write_text("not json", encoding="utf-8")
    (tmp_path / f"{record.run_id}.summary").write_text(
        json.dumps(
            {
                "run_id": record.run_id,
                "started_at": "2026-09-06T10:00:00Z",
                "finished_at": "2026-09-06T10:05:00Z",
                "project_tag": "RootProgram",
                "target_count": 1,
                "analyzer_count": 1,
                "issue_count": 2,
                "cancelled": False,
            }
        ),
        encoding="utf-8",
    )

    scan = scan_runs(runs_dir=tmp_path)

    # Without a path the sidecar cannot place the run in a project scope, so the
    # record decides and reports the damage.
    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [record.run_id]


def test_list_runs_summarizes_legacy_run_without_writing(tmp_path: Path) -> None:
    run_id = "20260906T100000000000Z"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    assert not (tmp_path / f"{run_id}.summary").exists()

    summaries = list_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in summaries] == [run_id]
    # Listing is a read; the missing sidecar is summarized in memory.
    assert not (tmp_path / f"{run_id}.summary").exists()


def test_delete_run_removes_summary_sidecar(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)

    assert delete_run(record.run_id, runs_dir=tmp_path) is True

    assert not (tmp_path / f"{record.run_id}.json").exists()
    assert not (tmp_path / f"{record.run_id}.summary").exists()


def test_prune_runs_removes_summary_sidecars(tmp_path: Path) -> None:
    for index in range(5):
        save_run(
            RunRecord(
                run_id="",
                started_at=f"2026-09-0{index}T10:00:00Z",
                finished_at=f"2026-09-0{index}T10:05:00Z",
                project_tag="RootProgram",
            ),
            runs_dir=tmp_path,
        )

    prune_runs(tmp_path, limit=2)

    remaining = {summary.run_id for summary in list_runs(runs_dir=tmp_path)}
    sidecars = {path.name[: -len(".summary")] for path in tmp_path.glob("*.summary")}
    assert sidecars == remaining
    assert len(remaining) == 2


def test_prune_runs_removes_orphan_acknowledgement_sidecars(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    orphan_id = "20260101T000000000000Z"
    for run_id in (record.run_id, orphan_id):
        (tmp_path / f"{run_id}.acknowledged").write_text(json.dumps(["a"]), encoding="utf-8")

    prune_runs(tmp_path, limit=5)

    assert (tmp_path / f"{record.run_id}.acknowledged").exists()
    assert not (tmp_path / f"{orphan_id}.acknowledged").exists()


def test_acknowledgements_round_trip_and_delete_with_the_run(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)

    assert save_run_acknowledgements(record.run_id, {"key-a", "key-b"}, runs_dir=tmp_path) is True
    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset({"key-a", "key-b"})

    assert save_run_acknowledgements(record.run_id, set(), runs_dir=tmp_path) is True
    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset()

    assert save_run_acknowledgements(record.run_id, {"key-a"}, runs_dir=tmp_path) is True
    assert delete_run(record.run_id, runs_dir=tmp_path) is True
    assert not (tmp_path / f"{record.run_id}.acknowledged").exists()
    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset()


def test_unreadable_acknowledgement_sidecar_means_no_acknowledgements(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.acknowledged").write_text("not json", encoding="utf-8")

    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset()


def test_prune_runs_removes_oldest_beyond_limit(tmp_path: Path) -> None:
    for index in range(5):
        record = RunRecord(
            run_id="",
            started_at=f"2026-09-0{index}T10:00:00Z",
            finished_at=f"2026-09-0{index}T10:05:00Z",
            project_tag="RootProgram",
        )
        save_run(record, runs_dir=tmp_path)

    removed = prune_runs(tmp_path, limit=2)

    assert removed == 3
    assert len(list_runs(runs_dir=tmp_path)) == 2


def test_load_run_returns_none_for_missing_or_unsupported_version(tmp_path: Path) -> None:
    assert load_run("missing", runs_dir=tmp_path) is None

    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"schema_version": 999, "run_id": "bad"}), encoding="utf-8")
    assert load_run("bad", runs_dir=tmp_path) is None

    path.write_text("not json", encoding="utf-8")
    assert load_run("bad", runs_dir=tmp_path) is None


def test_run_record_and_summary_round_trip_project_path() -> None:
    record = RunRecord(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="RootProgram",
        project_path="/work/demo.slproj",
    )

    restored = RunRecord.from_dict(record.to_dict())
    assert restored.project_path == "/work/demo.slproj"

    summary = RunSummary.from_record(restored)
    assert summary.project_path == "/work/demo.slproj"
    assert RunSummary.from_dict(summary.to_dict()) == summary


def test_legacy_run_records_default_project_path_to_empty() -> None:
    record_payload = _sample_record().to_dict()
    record_payload.pop("project_path")

    assert RunRecord.from_dict(record_payload).project_path == ""

    summary_payload = RunSummary(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="t",
        target_count=0,
        analyzer_count=0,
        issue_count=0,
        cancelled=False,
    ).to_dict()
    summary_payload.pop("project_path")

    assert RunSummary.from_dict(summary_payload).project_path == ""


def test_save_and_load_run_persists_project_path(tmp_path: Path) -> None:
    project_path = str(tmp_path / "demo.slproj")
    record = save_run(
        RunRecord(
            run_id="",
            started_at="2026-09-06T10:00:00Z",
            finished_at="2026-09-06T10:05:00Z",
            project_tag="RootProgram",
            project_path=project_path,
        ),
        runs_dir=tmp_path,
    )

    loaded = load_run(record.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.project_path == project_path

    summaries = list_runs(runs_dir=tmp_path)
    assert summaries[0].project_path == project_path


def test_importing_runs_first_does_not_hit_a_circular_import() -> None:
    repository_root = Path(__file__).resolve().parents[2]

    completed = subprocess.run(
        [sys.executable, "-c", "import sattlint.runs"],
        cwd=repository_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_save_run_generates_distinct_ids_and_leaves_no_temp_files(tmp_path: Path) -> None:
    first = save_run(_sample_record(), runs_dir=tmp_path)
    second = save_run(_sample_record(), runs_dir=tmp_path)

    assert first.run_id != second.run_id
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert list(tmp_path.glob("*.tmp")) == []


def test_save_run_never_overwrites_a_supplied_existing_id(tmp_path: Path) -> None:
    first = save_run(_sample_record(), runs_dir=tmp_path)
    second = save_run(
        RunRecord(
            run_id=first.run_id,
            started_at="2026-09-06T10:00:00Z",
            finished_at="2026-09-06T10:06:00Z",
            project_tag="RootProgram",
        ),
        runs_dir=tmp_path,
    )

    assert second.run_id != first.run_id
    assert load_run(first.run_id, runs_dir=tmp_path) is not None
    assert load_run(second.run_id, runs_dir=tmp_path) is not None


def test_load_and_delete_reject_ids_that_escape_the_runs_directory(tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    outside = tmp_path / "secret.json"
    outside.write_text("{}", encoding="utf-8")

    assert load_run("../secret", runs_dir=runs_dir) is None
    assert delete_run("../secret", runs_dir=runs_dir) is False
    assert outside.exists()


def test_save_run_replaces_an_id_that_escapes_the_runs_directory(tmp_path: Path) -> None:
    runs_dir = tmp_path / "runs"
    stored = save_run(
        RunRecord(
            run_id="../escaped",
            started_at="2026-09-06T10:00:00Z",
            finished_at="2026-09-06T10:05:00Z",
            project_tag="RootProgram",
        ),
        runs_dir=runs_dir,
    )

    assert stored.run_id != "../escaped"
    assert not (tmp_path / "escaped.json").exists()
    assert (runs_dir / f"{stored.run_id}.json").exists()


def test_corrupt_record_fields_reject_the_whole_record(tmp_path: Path) -> None:
    run_id = "20260906T100000000000Z"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["started_at"] = 5
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    assert load_run(run_id, runs_dir=tmp_path) is None
    assert list_runs(runs_dir=tmp_path) == ()


def test_corrupt_summary_sidecar_falls_back_to_the_run_record(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.summary").write_text(json.dumps({"issue_count": "many"}), encoding="utf-8")

    summaries = list_runs(runs_dir=tmp_path)

    assert [summary.issue_count for summary in summaries] == [1]


def test_prune_runs_collects_orphan_summary_sidecars(tmp_path: Path) -> None:
    orphan = RunSummary(
        run_id="20260101T000000000000Z",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="RootProgram",
        target_count=1,
        analyzer_count=1,
        issue_count=0,
        cancelled=False,
    )
    (tmp_path / f"{orphan.run_id}.summary").write_text(json.dumps(orphan.to_dict()), encoding="utf-8")

    prune_runs(tmp_path, limit=5)

    assert not (tmp_path / f"{orphan.run_id}.summary").exists()


def test_prune_runs_keeps_old_schema_files(tmp_path: Path) -> None:
    save_run(
        RunRecord(
            run_id="",
            started_at="2026-09-01T10:00:00Z",
            finished_at="2026-09-01T10:05:00Z",
            project_tag="RootProgram",
        ),
        runs_dir=tmp_path,
    )
    old_path = tmp_path / "0000bad.json"
    old_path.write_text(json.dumps({"schema_version": 999, "run_id": "0000bad"}), encoding="utf-8")

    removed = prune_runs(tmp_path, limit=1)

    assert removed == 0
    assert old_path.exists()


def _record_with_finding(finding: AnalysisFinding) -> RunRecord:
    return RunRecord(
        run_id="run-1",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(finding,),
                    ),
                ),
            ),
        ),
    )


def test_finding_identity_does_not_collide_on_delimiter_text() -> None:
    first = _record_with_finding(
        AnalysisFinding(
            kind="unused",
            rule_id="a\x1fb",
            message="declared but never read",
            module_path=("Demo", "A"),
        )
    )
    second = _record_with_finding(
        AnalysisFinding(
            kind="unused\x1fa",
            rule_id="b",
            message="declared but never read",
            module_path=("Demo", "A"),
        )
    )
    first_parts = ("Demo", "variables", "unused", "a\x1fb", "Demo.A", "", "", "declared but never read", "{}")
    second_parts = ("Demo", "variables", "unused\x1fa", "b", "Demo.A", "", "", "declared but never read", "{}")

    assert "\x1f".join(first_parts) == "\x1f".join(second_parts)
    assert flat_findings(first)[0].id != flat_findings(second)[0].id


def _record_with_output_lines(output_lines: tuple[str, ...]) -> RunRecord:
    return RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="RootProgram",
        output_lines=output_lines,
    )


def test_save_run_does_not_store_session_output(tmp_path: Path) -> None:
    record = _record_with_output_lines(tuple(f"output line {index} " + "x" * 40 for index in range(50)))

    stored = save_run(record, runs_dir=tmp_path)

    assert stored.truncated is False
    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.output_lines == ()
    assert loaded.output_line_count == 50
    payload = json.loads((tmp_path / f"{stored.run_id}.json").read_text(encoding="utf-8"))
    assert "output_lines" not in payload
    assert payload["output_line_count"] == 50
    summary_payload = json.loads((tmp_path / f"{stored.run_id}.summary").read_text(encoding="utf-8"))
    assert summary_payload["run_id"] == stored.run_id


def test_save_run_does_not_store_analyzer_summary(tmp_path: Path) -> None:
    record = RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="RootProgram",
        project_analyzers=(
            RunAnalyzerRecord(
                key="variables",
                name="Variable issues",
                status="completed",
                summary="s" * 500,
            ),
        ),
    )

    stored = save_run(record, runs_dir=tmp_path)

    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.project_analyzers[0].summary is None
    payload = json.loads((tmp_path / f"{stored.run_id}.json").read_text(encoding="utf-8"))
    assert "summary" not in payload["project_analyzers"][0]


def test_save_run_does_not_store_the_module_tree_so_findings_survive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A large module tree used to consume the whole record budget before the
    # findings were written, leaving a stored run with no findings at all.
    monkeypatch.setattr(runs_io, "RUN_RECORD_MAX_BYTES", 8 * 1024)
    findings = tuple(
        AnalysisFinding(kind="unused", message=f"finding {index}", module_path=("Demo", "Step")) for index in range(3)
    )
    module = RunModuleRecord(
        name="Demo",
        children=tuple(RunModuleRecord(name=f"Step{index}", kind="Step") for index in range(2000)),
    )
    record = RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                module=module,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=findings,
                    ),
                ),
            ),
        ),
    )

    stored = save_run(record, runs_dir=tmp_path)

    assert stored.truncated is False
    payload = json.loads((tmp_path / f"{stored.run_id}.json").read_text(encoding="utf-8"))
    assert "module" not in payload["targets"][0]
    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert len(loaded.targets[0].analyzers[0].findings) == len(findings)


def test_save_run_leaves_a_normal_record_untruncated(tmp_path: Path) -> None:
    stored = save_run(_sample_record(), runs_dir=tmp_path)

    assert stored.truncated is False
    assert stored.truncation_note is None

    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert loaded.truncated is False
    assert loaded.truncation_note is None


def test_save_run_drops_findings_to_fit_the_record_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = 32 * 1024
    monkeypatch.setattr(runs_io, "RUN_RECORD_MAX_BYTES", cap)
    findings = tuple(
        AnalysisFinding(kind="unused", message=f"finding {index} " + "x" * 2000, module_path=("Demo",))
        for index in range(200)
    )
    record = RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        issue_count=len(findings),
                        findings=findings,
                    ),
                ),
            ),
        ),
    )

    stored = save_run(record, runs_dir=tmp_path)

    record_path = tmp_path / f"{stored.run_id}.json"
    assert record_path.stat().st_size <= cap
    assert stored.truncated is True
    assert stored.truncation_note is not None
    analyzer = stored.targets[0].analyzers[0]
    stored_count = len(analyzer.findings)
    assert 0 < stored_count < len(findings)
    assert f"stored {stored_count} of {len(findings)} findings" in stored.truncation_note
    assert stored.reported_occurrences == len(findings)
    assert stored.occurrence_count == stored_count

    loaded = load_run(stored.run_id, runs_dir=tmp_path)
    assert loaded is not None
    assert len(loaded.targets[0].analyzers[0].findings) == stored_count
    assert loaded.truncated is True
    assert loaded.reported_occurrences == len(findings)
    summary_payload = json.loads((tmp_path / f"{stored.run_id}.summary").read_text(encoding="utf-8"))
    assert summary_payload["occurrences"] == stored_count
    assert summary_payload["reported_occurrences"] == len(findings)


def test_an_untruncated_record_reports_no_reported_count(tmp_path: Path) -> None:
    stored = save_run(_sample_record(), runs_dir=tmp_path)

    assert stored.reported_occurrence_count is None
    assert stored.reported_occurrences == stored.occurrence_count == 1


def test_saved_record_bytes_match_the_canonical_serialization(tmp_path: Path) -> None:
    stored = save_run(_sample_record(), runs_dir=tmp_path)

    written = (tmp_path / f"{stored.run_id}.json").read_bytes()

    # The cap counts bytes, so the writer must emit the canonical serialization
    # without translating newlines. Windows text mode would turn every "\n"
    # into "\r\n" and grow the file past the size the bound was checked against.
    expected = json.dumps(
        json.loads(written),
        ensure_ascii=True,
        indent=2,
        sort_keys=True,
    ).encode("utf-8")
    assert written == expected
    assert b"\r\n" not in written


def test_legacy_run_records_default_truncation_fields() -> None:
    payload = _sample_record().to_dict()
    payload.pop("truncated")
    payload.pop("truncation_note")

    restored = RunRecord.from_dict(payload)

    assert restored.truncated is False
    assert restored.truncation_note is None


def test_legacy_run_record_without_truncation_fields_still_loads(tmp_path: Path) -> None:
    run_id = "20260906T100000000000Z"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload.pop("truncated")
    payload.pop("truncation_note")
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_run(run_id, runs_dir=tmp_path)

    assert loaded is not None
    assert loaded.truncated is False
    assert loaded.truncation_note is None


def test_run_record_round_trips_status_and_failures() -> None:
    failure = RunFailure(
        kind="target",
        message="root module could not be parsed",
        target="Other",
        path="/work/programs/Other.s",
        line=12,
        column=4,
    )
    record = replace(
        _sample_record(),
        status="failed",
        failures=(failure,),
        failure_message="Analysis stopped because 1 target could not be loaded.",
    )

    restored = RunRecord.from_dict(record.to_dict())

    assert restored.status == "failed"
    assert restored.failures == (failure,)
    assert restored.failure_message == record.failure_message
    assert restored.effective_status == "failed"

    summary = RunSummary.from_record(restored)
    assert summary.status == "failed"
    assert summary.failure_count == 1
    assert RunSummary.from_dict(summary.to_dict()) == summary


def test_legacy_run_records_default_to_a_completed_status() -> None:
    payload = _sample_record().to_dict()
    payload.pop("status")
    payload.pop("failures")
    payload.pop("failure_message")

    record = RunRecord.from_dict(payload)

    assert record.status == "ok"
    assert record.failures == ()
    assert record.failure_message is None
    assert record.effective_status == "ok"


def test_run_status_and_failure_count_derive_from_a_failed_analyzer() -> None:
    record = replace(_sample_record(), status="ok")
    target = record.targets[0]
    failed = replace(target.analyzers[0], status="failed", summary="engine error")
    record = replace(record, targets=(replace(target, analyzers=(failed,)),))

    assert record.effective_status == "failed"
    summary = RunSummary.from_record(record)
    assert summary.status == "failed"
    assert summary.failure_count == 1


def test_scan_runs_reports_unknown_schema_and_unreadable_records(tmp_path: Path) -> None:
    readable = save_run(_sample_record(), runs_dir=tmp_path)
    unknown = tmp_path / "0000unknown.json"
    unknown.write_text(
        json.dumps({"schema_version": 999, "run_id": "0000unknown", "project_path": "/work/demo.slproj"}),
        encoding="utf-8",
    )
    broken = tmp_path / "0000broken.json"
    broken.write_text("not json", encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in scan.summaries] == [readable.run_id]
    assert {entry.run_id: entry.reason for entry in scan.skipped} == {
        "0000unknown": "unknown_schema",
        "0000broken": "unreadable",
    }
    skipped_unknown = next(entry for entry in scan.skipped if entry.run_id == "0000unknown")
    assert skipped_unknown.project_path == "/work/demo.slproj"
    assert list_runs(runs_dir=tmp_path) == scan.summaries
    assert load_run("0000unknown", runs_dir=tmp_path) is None


def test_scan_runs_ignores_a_summary_sidecar_from_another_schema(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    summary_path = tmp_path / f"{record.run_id}.summary"
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    payload["schema_version"] = 999
    summary_path.write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    # The record itself is current, so listing summarizes it and ignores the
    # foreign sidecar instead of hiding a run that can be read.
    assert [summary.run_id for summary in scan.summaries] == [record.run_id]
    assert scan.summaries[0].issue_count == 1
    assert scan.skipped == ()


def test_prune_unreadable_runs_keeps_every_readable_record(tmp_path: Path) -> None:
    kept = [save_run(_sample_record(), runs_dir=tmp_path) for _ in range(2)]
    (tmp_path / "0000unknown.json").write_text(
        json.dumps({"schema_version": 999, "run_id": "0000unknown"}), encoding="utf-8"
    )
    (tmp_path / "0000broken.json").write_text("not json", encoding="utf-8")

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert report.removed == 1
    assert report.unreadable == 1
    assert report.over_limit == 0
    assert report.kept == 2
    assert report.protected == 1
    assert report.removed_run_ids == ("0000broken",)
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {record.run_id for record in kept}
    # A record from another schema version may still be readable by the build
    # that wrote it, so it is left for an explicit --force.
    assert (tmp_path / "0000unknown.json").exists()
    assert not (tmp_path / "0000broken.json").exists()


def test_prune_unreadable_runs_drops_older_readable_records_only_with_keep(tmp_path: Path) -> None:
    run_ids = ["20260101T000000000000Z-aaa", "20260102T000000000000Z-bbb", "20260103T000000000000Z-ccc"]
    for run_id in run_ids:
        save_run(
            RunRecord(
                run_id=run_id,
                started_at="2026-01-01T00:00:00Z",
                finished_at="2026-01-01T00:00:01Z",
                project_tag="RootProgram",
            ),
            runs_dir=tmp_path,
        )

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=1, all_projects=True)

    assert report.removed == 2
    assert report.unreadable == 0
    assert report.over_limit == 2
    assert report.kept == 1
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [run_ids[-1]]


def _save_project_run(runs_dir: Path, run_id: str, project_path: str) -> RunRecord:
    return save_run(
        RunRecord(
            run_id=run_id,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
            project_path=project_path,
        ),
        runs_dir=runs_dir,
    )


def test_prune_unreadable_runs_scopes_keep_to_one_project(tmp_path: Path) -> None:
    old_a = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    old_b = _save_project_run(tmp_path, "20260102T000000000000Z-b1", "/work/b.slproj")
    new_a = _save_project_run(tmp_path, "20260103T000000000000Z-a2", "/work/a.slproj")
    new_b = _save_project_run(tmp_path, "20260104T000000000000Z-b2", "/work/b.slproj")

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=1, project_path="/work/a.slproj")

    assert report.removed == 1
    assert report.over_limit == 1
    assert report.kept == 1
    assert report.removed_run_ids == (old_a.run_id,)
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {new_a.run_id, old_b.run_id, new_b.run_id}


def test_prune_unreadable_runs_all_projects_cuts_every_project(tmp_path: Path) -> None:
    old_a = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    old_b = _save_project_run(tmp_path, "20260102T000000000000Z-b1", "/work/b.slproj")
    new_a = _save_project_run(tmp_path, "20260103T000000000000Z-a2", "/work/a.slproj")
    new_b = _save_project_run(tmp_path, "20260104T000000000000Z-b2", "/work/b.slproj")

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=1, all_projects=True)

    assert report.over_limit == 3
    assert report.kept == 1
    assert set(report.removed_run_ids) == {old_a.run_id, new_a.run_id, old_b.run_id}
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [new_b.run_id]


def test_prune_unreadable_runs_needs_a_scope_before_cutting_readable_records(tmp_path: Path) -> None:
    first = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    second = _save_project_run(tmp_path, "20260102T000000000000Z-a2", "/work/a.slproj")

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=0)

    assert report.over_limit == 0
    assert report.kept == 2
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {first.run_id, second.run_id}


def test_prune_unreadable_runs_still_removes_unreadable_records_inside_a_scope(tmp_path: Path) -> None:
    kept_a = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    kept_b = _save_project_run(tmp_path, "20260102T000000000000Z-b1", "/work/b.slproj")
    (tmp_path / "0000broken.json").write_text("not json", encoding="utf-8")

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=1, project_path="/work/a.slproj")

    assert report.unreadable == 1
    assert report.over_limit == 0
    assert report.removed_run_ids == ("0000broken",)
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {kept_a.run_id, kept_b.run_id}


def test_prune_unreadable_runs_trusts_a_valid_sidecar_without_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    second = _save_project_run(tmp_path, "20260102T000000000000Z-a2", "/work/a.slproj")
    parsed: list[str] = []

    def _parse(path: Path, run_id: str) -> object:
        parsed.append(run_id)
        raise AssertionError("a valid sidecar must not be parsed")

    monkeypatch.setattr(runs_io, "_read_run_file", _parse)

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=1, project_path="/work/a.slproj")

    assert parsed == []
    assert report.kept == 1
    assert report.over_limit == 1
    assert report.removed_run_ids == (first.run_id,)
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [second.run_id]


def test_prune_unreadable_runs_still_cleans_records_without_a_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    (tmp_path / "0000broken.json").write_text("not json", encoding="utf-8")
    parsed: list[str] = []
    original_read = runs_io._read_run_file

    def _parse(path: Path, run_id: str) -> object:
        parsed.append(run_id)
        return original_read(path, run_id)

    monkeypatch.setattr(runs_io, "_read_run_file", _parse)

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert parsed == ["0000broken"]
    assert report.unreadable == 1
    assert report.removed_run_ids == ("0000broken",)
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [kept.run_id]


def test_forced_prune_still_parses_a_record_listed_by_a_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown = "20990101T000000000000Z-new"
    (tmp_path / f"{unknown}.json").write_text(
        json.dumps({"schema_version": 999, "run_id": unknown, "project_path": "/work/a.slproj"}),
        encoding="utf-8",
    )
    summary = RunSummary(
        run_id=unknown,
        started_at="2099-01-01T00:00:00Z",
        finished_at="2099-01-01T00:00:00Z",
        project_tag="RootProgram",
        target_count=1,
        analyzer_count=1,
        issue_count=0,
        cancelled=False,
        project_path="/work/a.slproj",
    )
    (tmp_path / f"{unknown}.summary").write_text(json.dumps(summary.to_dict()), encoding="utf-8")
    parsed: list[str] = []
    original_read = runs_io._read_run_file

    def _parse(path: Path, run_id: str) -> object:
        parsed.append(run_id)
        return original_read(path, run_id)

    monkeypatch.setattr(runs_io, "_read_run_file", _parse)

    report = prune_unreadable_runs(runs_dir=tmp_path, force=True)

    assert parsed == [unknown]
    assert report.removed_run_ids == (unknown,)
    assert not (tmp_path / f"{unknown}.json").exists()


def test_list_runs_project_scope_ignores_other_projects_without_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    _save_project_run(tmp_path, "20260102T000000000000Z-b1", "/work/b.slproj")
    parsed: list[str] = []

    def _parse(path: Path, run_id: str) -> object:
        parsed.append(run_id)
        raise AssertionError("a scoped sidecar must not be parsed")

    monkeypatch.setattr(runs_io, "_read_run_file", _parse)

    summaries = list_runs(runs_dir=tmp_path, project_path="/work/a.slproj")

    assert [summary.run_id for summary in summaries] == [first.run_id]
    assert parsed == []


def test_list_runs_project_scope_parses_only_sidecarless_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved_a = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    _save_project_run(tmp_path, "20260102T000000000000Z-b1", "/work/b.slproj")
    legacy_a_id = "20260103T000000000000Z-a2"
    legacy_b_id = "20260104T000000000000Z-b2"
    for run_id, project_path in ((legacy_a_id, "/work/a.slproj"), (legacy_b_id, "/work/b.slproj")):
        record = RunRecord(
            run_id=run_id,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
            project_path=project_path,
        )
        (tmp_path / f"{run_id}.json").write_text(json.dumps(record.to_dict()), encoding="utf-8")
    parsed: list[str] = []
    original_read = runs_io._read_run_file

    def _parse(path: Path, run_id: str) -> object:
        parsed.append(run_id)
        return original_read(path, run_id)

    monkeypatch.setattr(runs_io, "_read_run_file", _parse)

    summaries = list_runs(runs_dir=tmp_path, project_path="/work/a.slproj")

    assert [summary.run_id for summary in summaries] == [saved_a.run_id, legacy_a_id]
    assert sorted(parsed) == [legacy_a_id, legacy_b_id]


def test_scan_runs_project_scope_filters_unreadable_records_by_path(
    tmp_path: Path,
) -> None:
    other = tmp_path / "20260102T000000000000Z-b1.json"
    other.write_text(json.dumps({"schema_version": 9999, "project_path": "/work/b.slproj"}), encoding="utf-8")
    unattributed = tmp_path / "20260101T000000000000Z-a1.json"
    unattributed.write_text(json.dumps({"schema_version": 9999}), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path, project_path="/work/a.slproj")

    assert scan.summaries == ()
    assert [skipped.run_id for skipped in scan.skipped] == ["20260101T000000000000Z-a1"]


def test_project_path_key_ignores_blank_and_unresolvable_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert runs_io._project_path_key("   ") == ""

    raw = Path("/work/Demo.slproj")
    expected = os.path.normcase(str(raw))

    def _unresolvable(self: Path, *_args: object, **_kwargs: object) -> Path:
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", _unresolvable)

    assert runs_io._project_path_key(str(raw)) == expected


def test_run_history_policy_reads_the_merged_config() -> None:
    default = run_history_policy({})
    assert default == RunHistoryPolicy(enabled=True, limit=runs_io.DEFAULT_RUN_HISTORY_LIMIT)

    disabled = run_history_policy({"run_history": {"enabled": False, "limit": 0}})
    assert disabled == RunHistoryPolicy(enabled=False, limit=runs_io.DEFAULT_RUN_HISTORY_LIMIT)


def test_save_run_for_history_prunes_and_respects_a_disabled_policy(tmp_path: Path) -> None:
    def _record(run_id: str) -> RunRecord:
        return RunRecord(
            run_id=run_id,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
        )

    policy = RunHistoryPolicy(enabled=True, limit=1)
    first = save_run_for_history(_record("20260101T000000000000Z-aaa"), policy=policy, runs_dir=tmp_path)
    second = save_run_for_history(_record("20260102T000000000000Z-bbb"), policy=policy, runs_dir=tmp_path)

    assert first is not None
    assert second is not None
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [second.run_id]

    skipped = save_run_for_history(
        _record("20260103T000000000000Z-ccc"),
        policy=RunHistoryPolicy(enabled=False, limit=1),
        runs_dir=tmp_path,
    )

    assert skipped is None
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [second.run_id]


def test_save_run_for_history_applies_the_limit_per_project(tmp_path: Path) -> None:
    def _record(run_id: str, project_path: str) -> RunRecord:
        return RunRecord(
            run_id=run_id,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
            project_path=project_path,
        )

    policy = RunHistoryPolicy(enabled=True, limit=1)
    old_a = save_run_for_history(
        _record("20260101T000000000000Z-a1", "/work/a.slproj"), policy=policy, runs_dir=tmp_path
    )
    kept_b = save_run_for_history(
        _record("20260102T000000000000Z-b1", "/work/b.slproj"), policy=policy, runs_dir=tmp_path
    )
    new_a = save_run_for_history(
        _record("20260103T000000000000Z-a2", "/work/a.slproj"), policy=policy, runs_dir=tmp_path
    )

    assert old_a is not None
    assert kept_b is not None
    assert new_a is not None
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {new_a.run_id, kept_b.run_id}

    # Recording off still applies the limit, and still only to this project.
    disabled = RunHistoryPolicy(enabled=False, limit=1)
    assert (
        save_run_for_history(
            _record("20260104T000000000000Z-a3", "/work/a.slproj"),
            policy=disabled,
            runs_dir=tmp_path,
        )
        is None
    )
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {new_a.run_id, kept_b.run_id}


def test_a_run_saved_after_a_backwards_clock_step_stays_newest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Clock(datetime):
        """A controllable UTC clock for the run-id generator."""

        current = datetime(2026, 10, 10, 12, 0, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return cls.current if tz is None else cls.current.astimezone(tz)

    monkeypatch.setattr(runs_io, "datetime", _Clock)
    policy = RunHistoryPolicy(enabled=True, limit=1)

    def _record() -> RunRecord:
        return RunRecord(
            run_id="",
            started_at="2026-10-10T12:00:00Z",
            finished_at="2026-10-10T12:00:01Z",
            project_tag="RootProgram",
            project_path="/work/demo.slproj",
        )

    first = save_run_for_history(_record(), policy=policy, runs_dir=tmp_path)

    _Clock.current = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
    second = save_run_for_history(_record(), policy=policy, runs_dir=tmp_path)

    assert first is not None
    assert second is not None
    # The clock stepped back, so the new run's id sorts below the old one. The
    # write order must still place the new run first, and the limit must delete
    # the old one rather than the record that was just written.
    assert second.run_id < first.run_id
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [second.run_id]
    assert load_run(second.run_id, runs_dir=tmp_path) is not None
    assert load_run(first.run_id, runs_dir=tmp_path) is None


def test_save_run_for_history_still_cleans_unreadable_records_globally(tmp_path: Path) -> None:
    kept_b = _save_project_run(tmp_path, "20260101T000000000000Z-b1", "/work/b.slproj")
    broken = tmp_path / "0000broken.json"
    broken.write_text("not json", encoding="utf-8")

    stored = save_run_for_history(
        RunRecord(
            run_id="20260102T000000000000Z-a1",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
            project_path="/work/a.slproj",
        ),
        policy=RunHistoryPolicy(enabled=True, limit=5),
        runs_dir=tmp_path,
    )

    assert stored is not None
    assert not broken.exists()
    assert {summary.run_id for summary in list_runs(runs_dir=tmp_path)} == {stored.run_id, kept_b.run_id}


def test_runs_dir_location_is_the_cache_child_without_creating_it(tmp_path: Path) -> None:
    location = runs_dir_location()

    assert location == tmp_path / "cache" / "runs"
    assert not location.exists()


def _record_with_findings_in_every_bucket() -> RunRecord:
    def _analyzer(key: str, *messages: str) -> RunAnalyzerRecord:
        return RunAnalyzerRecord(
            key=key,
            name=key,
            status="completed",
            findings=tuple(
                AnalysisFinding(kind="unused", message=message, module_path=("Demo",)) for message in messages
            ),
        )

    return RunRecord(
        run_id="run-1",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                analyzers=(_analyzer("variables", "first"), _analyzer("dataflow")),
            ),
        ),
        project_analyzers=(_analyzer("project-a", "second", "third"), _analyzer("project-b")),
    )


def test_dropping_findings_cuts_target_analyzers_before_project_analyzers() -> None:
    record = _record_with_findings_in_every_bucket()

    bounded = runs_io._drop_findings(record, 2)

    target_analyzers = bounded.targets[0].analyzers
    assert [finding.message for finding in target_analyzers[0].findings] == []
    assert target_analyzers[1].findings == ()
    project_analyzers = bounded.project_analyzers
    assert [finding.message for finding in project_analyzers[0].findings] == ["second"]
    assert project_analyzers[1].findings == ()
    # The bounded record is a copy; the caller's record keeps every finding.
    assert len(record.targets[0].analyzers[0].findings) == 1
    assert len(record.project_analyzers[0].findings) == 2


def test_a_record_with_no_dropped_findings_is_returned_unchanged() -> None:
    record = _record_with_findings_in_every_bucket()

    assert runs_io._with_stored_findings(record, 0, 4) is record


def test_an_oversized_record_without_findings_is_marked_truncated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = 2048
    monkeypatch.setattr(runs_io, "RUN_RECORD_MAX_BYTES", cap)
    record = RunRecord(
        run_id="",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_analyzers=(RunAnalyzerRecord(key="variables", name="x" * 4096, status="completed"),),
    )

    stored = save_run(record, runs_dir=tmp_path)

    assert stored.truncated is True
    assert stored.truncation_note is not None
    assert f"still exceeds {cap} bytes" in stored.truncation_note
    assert stored.project_analyzers[0].name == "x" * 4096
    assert (tmp_path / f"{stored.run_id}.json").stat().st_size > cap


def test_an_oversized_record_drops_findings_that_cannot_fit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = 2048
    monkeypatch.setattr(runs_io, "RUN_RECORD_MAX_BYTES", cap)
    finding = AnalysisFinding(kind="unused", message="declared but never read", module_path=("Demo",))
    record = RunRecord(
        run_id="",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_analyzers=(
            RunAnalyzerRecord(
                key="variables",
                name="x" * 4096,
                status="completed",
                findings=(finding,),
            ),
        ),
    )

    stored = save_run(record, runs_dir=tmp_path)

    assert stored.truncated is True
    assert stored.project_analyzers[0].findings == ()
    assert stored.truncation_note is not None
    assert "stored 0 of 1 findings" in stored.truncation_note
    assert f"still exceeds {cap} bytes" in stored.truncation_note


def test_save_run_regenerates_an_id_that_collides_with_a_stored_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = save_run(
        RunRecord(
            run_id="20260101T000000000000Z-fixed",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="Demo",
        ),
        runs_dir=tmp_path,
    )
    generated = iter(["20260101T000000000000Z-fixed", "20990101T000000000000Z-unique"])
    monkeypatch.setattr(runs_io, "_generate_run_id", lambda: next(generated))

    stored = save_run(
        RunRecord(
            run_id="../escape",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="Demo",
        ),
        runs_dir=tmp_path,
    )

    assert stored.run_id == "20990101T000000000000Z-unique"
    assert (tmp_path / f"{existing.run_id}.json").exists()
    assert (tmp_path / f"{stored.run_id}.json").exists()


def test_prune_with_a_negative_limit_keeps_every_record(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)

    assert prune_runs(tmp_path, limit=-1) == 0
    assert load_run(record.run_id, runs_dir=tmp_path) is not None


def test_prune_on_a_missing_runs_directory_removes_nothing(tmp_path: Path) -> None:
    assert prune_runs(tmp_path / "missing", limit=5) == 0


def test_prune_unreadable_on_a_missing_runs_directory_reports_nothing(tmp_path: Path) -> None:
    report = prune_unreadable_runs(runs_dir=tmp_path / "missing")

    assert report == PruneReport()
    assert report.kept == 0


def test_prune_unreadable_leaves_a_record_path_that_cannot_be_removed(tmp_path: Path) -> None:
    blocked = tmp_path / "0000blocked.json"
    blocked.mkdir()

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert report.removed == 0
    assert report.unreadable == 0
    assert blocked.is_dir()


def test_prune_unreadable_continues_when_a_readable_record_cannot_be_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = _save_project_run(tmp_path, "20260101T000000000000Z-a1", "/work/a.slproj")
    new = _save_project_run(tmp_path, "20260102T000000000000Z-a2", "/work/a.slproj")
    locked = tmp_path / f"{old.run_id}.json"
    original_unlink = Path.unlink

    def _unlink(path: Path, missing_ok: bool = False) -> None:
        if path == locked:
            raise OSError("locked record")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _unlink)

    report = prune_unreadable_runs(runs_dir=tmp_path, keep=0, project_path="/work/a.slproj")

    assert report.removed == 1
    assert report.over_limit == 1
    assert report.kept == 1
    assert report.removed_run_ids == (new.run_id,)
    assert locked.exists()


def test_save_run_for_history_returns_none_without_a_usable_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runs_io, "get_runs_dir_or_none", lambda: None)

    stored = save_run_for_history(_sample_record(), policy=RunHistoryPolicy(), runs_dir=None)

    assert stored is None


def test_save_run_for_history_returns_none_when_the_record_cannot_be_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _refuse(*_args: object, **_kwargs: object) -> RunRecord:
        raise OSError("disk is full")

    monkeypatch.setattr(runs_io, "save_run", _refuse)

    stored = save_run_for_history(_sample_record(), policy=RunHistoryPolicy(), runs_dir=tmp_path)

    assert stored is None
    assert list(tmp_path.glob("*.json")) == []


def test_delete_run_returns_false_when_the_record_cannot_be_removed(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-blocked"
    blocked = tmp_path / f"{run_id}.json"
    blocked.mkdir()

    assert delete_run(run_id, runs_dir=tmp_path) is False
    assert blocked.is_dir()


@pytest.mark.parametrize(
    "sidecar",
    [
        "not json",
        "[]",
        {"run_id": "x", "started_at": "s", "project_path": ""},
        {"run_id": "x", "started_at": "s", "project_path": "", "occurrences": 1, "target_count": "many"},
    ],
    ids=["invalid-json", "not-an-object", "no-count", "corrupt-count"],
)
def test_an_unusable_summary_sidecar_falls_back_to_the_record(tmp_path: Path, sidecar: object) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    text = sidecar if isinstance(sidecar, str) else json.dumps(sidecar)
    (tmp_path / f"{record.run_id}.summary").write_text(text, encoding="utf-8")

    summaries = list_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in summaries] == [record.run_id]
    assert summaries[0].issue_count == 1


def test_acknowledgements_reject_an_id_that_is_not_a_file_name(tmp_path: Path) -> None:
    assert load_run_acknowledgements("../escape", runs_dir=tmp_path) == frozenset()
    assert save_run_acknowledgements("../escape", {"key-a"}, runs_dir=tmp_path) is False


def test_saving_acknowledgements_fails_when_the_sidecar_cannot_be_written(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-blocked"
    (tmp_path / f"{run_id}.acknowledged").mkdir()

    assert save_run_acknowledgements(run_id, {"key-a"}, runs_dir=tmp_path) is False
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize("payload", [{}, "text"], ids=["object", "text"])
def test_an_acknowledgement_sidecar_that_is_not_a_list_means_no_acknowledgements(
    tmp_path: Path,
    payload: object,
) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.acknowledged").write_text(json.dumps(payload), encoding="utf-8")

    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset()


def test_only_string_acknowledgement_keys_are_loaded(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.acknowledged").write_text(json.dumps([5, "key-a", None]), encoding="utf-8")

    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset({"key-a"})


def test_a_failed_record_write_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "record.json"

    with pytest.raises(TypeError):
        runs_io._atomic_write_json(target, object())

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_save_run_survives_a_summary_sidecar_that_cannot_be_written(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-summary"
    (tmp_path / f"{run_id}.summary").mkdir()

    stored = save_run(
        RunRecord(
            run_id=run_id,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="Demo",
        ),
        runs_dir=tmp_path,
    )

    assert stored.run_id == run_id
    assert (tmp_path / f"{run_id}.json").exists()
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [run_id]


def test_a_run_file_that_is_not_a_json_object_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "0000list.json").write_text("[]", encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [(entry.run_id, entry.reason, entry.detail) for entry in scan.skipped] == [
        ("0000list", "unreadable", "the file is not a JSON object")
    ]


def test_a_record_with_a_corrupt_unrequired_field_is_skipped_with_the_reason(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-corrupt"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["cancelled"] = "yes"
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    [skipped] = scan.skipped
    assert skipped.reason == "unreadable"
    assert skipped.detail == "run field 'cancelled' must be a boolean"


def test_verified_listing_reports_an_unreadable_record_without_a_sidecar(tmp_path: Path) -> None:
    (tmp_path / "0000broken.json").write_text("not json", encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path, verify=True)

    assert scan.summaries == ()
    [skipped] = scan.skipped
    assert skipped.run_id == "0000broken"
    assert skipped.reason == "unreadable"
    assert skipped.detail == "the file is not valid JSON"
    assert skipped.project_path == ""


def test_a_record_nested_beyond_the_bucket_limit_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-nested"
    node: dict[str, object] = {"name": "Leaf"}
    for _ in range(runs_io._MAX_BUCKET_DEPTH + 2):
        node = {"module": node}
    payload: dict[str, object] = {
        "schema_version": RUN_RECORD_SCHEMA_VERSION,
        "run_id": run_id,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "project_tag": "Demo",
        "targets": [node],
    }
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    [skipped] = scan.skipped
    assert skipped.reason == "unreadable"
    assert "nested too deeply" in skipped.detail


def test_a_nested_bucket_that_is_not_a_list_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-bucket"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["targets"] = [{"target_name": "Demo", "analyzers": [{"key": "variables", "findings": "bad"}]}]
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    [skipped] = scan.skipped
    assert skipped.detail == "field 'targets[0].analyzers[0].findings' must be a list"


def test_a_legacy_record_with_a_module_tree_loads_it(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-module"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["targets"] = [
        {
            "target_name": "Demo",
            "is_library": False,
            "module": {
                "name": "Demo",
                "kind": "SingleModule",
                "moduletype_name": "DemoType",
                "children": [{"name": "Step", "kind": "FrameModule", "moduletype_name": None, "children": []}],
            },
            "analyzers": [],
        }
    ]
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    record = load_run(run_id, runs_dir=tmp_path)

    assert record is not None
    module = record.targets[0].module
    assert module is not None
    assert (module.name, module.kind, module.moduletype_name) == ("Demo", "SingleModule", "DemoType")
    assert module.children[0].name == "Step"


def test_a_record_with_a_non_text_project_tag_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-tag"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["project_tag"] = 5
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert scan.skipped[0].detail == "required field 'project_tag' must be a string"


def test_a_record_with_a_non_list_targets_bucket_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260101T000000000000Z-targets"
    payload = _sample_record().to_dict()
    payload["run_id"] = run_id
    payload["targets"] = "Demo"
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert scan.skipped[0].detail == "required field 'targets' must be a list"


def test_prune_runs_skips_a_record_that_cannot_be_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = save_run(
        RunRecord(
            run_id="20260101T000000000000Z-old",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="Demo",
        ),
        runs_dir=tmp_path,
    )
    newest = save_run(
        RunRecord(
            run_id="20260102T000000000000Z-newest",
            started_at="2026-01-02T00:00:00Z",
            finished_at="2026-01-02T00:00:01Z",
            project_tag="Demo",
        ),
        runs_dir=tmp_path,
    )
    locked = tmp_path / f"{old.run_id}.json"
    original_unlink = Path.unlink

    def _unlink(path: Path, missing_ok: bool = False) -> None:
        if path == locked:
            raise OSError("locked record")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _unlink)

    assert prune_runs(tmp_path, limit=1) == 0
    assert locked.exists()
    assert load_run(newest.run_id, runs_dir=tmp_path) is not None


def test_invalid_utf8_in_a_run_record_is_skipped_not_raised(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    runs_io._remove_summary(tmp_path, record.run_id)
    (tmp_path / f"{record.run_id}.json").write_bytes(b'{"run_id": "\x80"}')

    assert list_runs(runs_dir=tmp_path) == ()


def test_invalid_utf8_in_a_summary_falls_back_to_the_record(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.summary").write_bytes(b"\x80")

    summaries = list_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in summaries] == [record.run_id]


def test_invalid_utf8_in_acknowledgements_is_treated_as_empty(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    save_run_acknowledgements(record.run_id, {"key"}, runs_dir=tmp_path)
    (tmp_path / f"{record.run_id}.acknowledged").write_bytes(b"\x80")

    assert load_run_acknowledgements(record.run_id, runs_dir=tmp_path) == frozenset()


def test_a_summary_with_another_run_id_is_rejected(tmp_path: Path) -> None:
    record = save_run(_sample_record(), runs_dir=tmp_path)
    summary_path = runs_io._summary_path(tmp_path, record.run_id)
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    payload["run_id"] = "another-run"
    summary_path.write_text(json.dumps(payload), encoding="utf-8")

    assert runs_io._read_summary_sidecar(tmp_path, record.run_id) is None
    assert [summary.run_id for summary in list_runs(runs_dir=tmp_path)] == [record.run_id]


def test_prune_never_removes_the_record_it_just_wrote(tmp_path: Path) -> None:
    record = save_run(replace(_sample_record(), project_path="/work/demo.slproj"), runs_dir=tmp_path)

    prune_unreadable_runs(
        runs_dir=tmp_path,
        keep=0,
        project_path="/work/demo.slproj",
        keep_run_id=record.run_id,
    )

    assert load_run(record.run_id, runs_dir=tmp_path) is not None


def test_reads_degrade_when_the_cache_directory_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runs_io, "get_runs_dir_or_none", lambda: None)

    assert load_run("run-1") is None
    assert delete_run("run-1") is False
    assert load_run_acknowledgements("run-1") == frozenset()


def test_a_summary_without_count_fields_is_ignored(tmp_path: Path) -> None:
    runs_io._summary_path(tmp_path, "run-1").write_text(
        json.dumps({"run_id": "run-1", "started_at": "2026-01-01T00:00:00Z", "project_path": ""}),
        encoding="utf-8",
    )

    assert runs_io._read_summary_sidecar(tmp_path, "run-1") is None


def test_a_summary_with_an_invalid_field_is_ignored(tmp_path: Path) -> None:
    runs_io._summary_path(tmp_path, "run-1").write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "started_at": "2026-01-01T00:00:00Z",
                "project_path": "",
                "occurrences": 1,
                "finding_count": "not a number",
            }
        ),
        encoding="utf-8",
    )

    assert runs_io._read_summary_sidecar(tmp_path, "run-1") is None


def test_a_record_with_another_run_id_is_reported_unreadable(tmp_path: Path) -> None:
    (tmp_path / "run-1.json").write_text(json.dumps({"run_id": "another-run"}), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert len(scan.skipped) == 1
    assert scan.skipped[0].reason == "unreadable"


def test_reported_occurrences_falls_back_to_the_issue_count() -> None:
    summary = RunSummary(
        run_id="run-1",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        target_count=1,
        analyzer_count=1,
        issue_count=5,
        cancelled=False,
    )

    assert summary.reported_occurrences == 5
    assert replace(summary, reported_occurrence_count=9).reported_occurrences == 9
