"""Schema-version reporting for stored run records."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.runs import (
    RUN_RECORD_SCHEMA_VERSION,
    RunRecord,
    list_runs,
    load_run,
    prune_runs,
    prune_unreadable_runs,
    save_run,
    scan_runs,
)


def _write_record(path: Path, run_id: str, *, version: object) -> None:
    payload: dict[str, object] = {
        "schema_version": version,
        "run_id": run_id,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "project_tag": "RootProgram",
        "project_path": "/work/demo.slproj",
        "targets": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _current_payload(run_id: str) -> dict[str, object]:
    return {
        "schema_version": RUN_RECORD_SCHEMA_VERSION,
        "run_id": run_id,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "project_tag": "RootProgram",
        "project_path": "/work/demo.slproj",
        "targets": [],
    }


def _write_summary(path: Path, run_id: str, *, version: object | None) -> None:
    payload: dict[str, object] = {
        "run_id": run_id,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "project_tag": "RootProgram",
        "project_path": "/work/demo.slproj",
        "target_count": 1,
        "analyzer_count": 1,
        "issue_count": 0,
        "cancelled": False,
    }
    if version is not None:
        payload["schema_version"] = version
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("version", [0, RUN_RECORD_SCHEMA_VERSION + 1])
def test_a_foreign_run_record_is_reported_as_skipped_not_missing(tmp_path: Path, version: int) -> None:
    run_id = "20260101T000000000000Z-foreign"
    _write_record(tmp_path / f"{run_id}.json", run_id, version=version)

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert len(scan.skipped) == 1
    skipped = scan.skipped[0]
    assert skipped.run_id == run_id
    assert skipped.reason == "unknown_schema"
    assert skipped.project_path == "/work/demo.slproj"
    assert f"version {version}" in skipped.detail
    assert f"reads version {RUN_RECORD_SCHEMA_VERSION}" in skipped.detail
    assert load_run(run_id, runs_dir=tmp_path) is None
    assert list_runs(runs_dir=tmp_path) == ()


@pytest.mark.parametrize(
    "sidecar_version",
    [RUN_RECORD_SCHEMA_VERSION - 1, RUN_RECORD_SCHEMA_VERSION + 1],
)
def test_a_sidecar_from_another_version_does_not_mask_a_skipped_record(
    tmp_path: Path,
    sidecar_version: int | None,
) -> None:
    run_id = "20260102T000000000000Z-foreign"
    version = RUN_RECORD_SCHEMA_VERSION + 1
    _write_record(tmp_path / f"{run_id}.json", run_id, version=version)
    _write_summary(tmp_path / f"{run_id}.summary", run_id, version=sidecar_version)

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert scan.skipped[0].reason == "unknown_schema"


def test_a_current_record_with_a_current_sidecar_is_listed_normally(tmp_path: Path) -> None:
    stored = save_run(
        RunRecord(
            run_id="",
            started_at="2026-01-03T00:00:00Z",
            finished_at="2026-01-03T00:00:01Z",
            project_tag="RootProgram",
        ),
        runs_dir=tmp_path,
    )

    scan = scan_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in scan.summaries] == [stored.run_id]
    assert scan.skipped == ()


def test_a_valid_sidecar_lists_a_record_that_fails_to_open(tmp_path: Path) -> None:
    run_id = "20260102T000000000000Z-corrupt"
    (tmp_path / f"{run_id}.json").write_text("not json", encoding="utf-8")
    _write_summary(tmp_path / f"{run_id}.summary", run_id, version=RUN_RECORD_SCHEMA_VERSION)

    scan = scan_runs(runs_dir=tmp_path)

    # Listing trusts the sidecar; the record is validated when it is opened.
    assert [summary.run_id for summary in scan.summaries] == [run_id]
    assert scan.skipped == ()
    assert load_run(run_id, runs_dir=tmp_path) is None


def test_a_versionless_sidecar_lists_without_parsing_the_record(tmp_path: Path) -> None:
    run_id = "20260102T000000000000Z-legacy"
    (tmp_path / f"{run_id}.json").write_text("not json", encoding="utf-8")
    _write_summary(tmp_path / f"{run_id}.summary", run_id, version=None)

    scan = scan_runs(runs_dir=tmp_path)

    assert [summary.run_id for summary in scan.summaries] == [run_id]
    assert scan.skipped == ()


def test_retention_does_not_delete_a_foreign_record(tmp_path: Path) -> None:
    readable = save_run(
        RunRecord(
            run_id="20260101T000000000000Z-readable",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
        ),
        runs_dir=tmp_path,
    )
    foreign_id = "20260102T000000000000Z-foreign"
    _write_record(tmp_path / f"{foreign_id}.json", foreign_id, version=RUN_RECORD_SCHEMA_VERSION + 1)

    removed = prune_runs(tmp_path, limit=0)

    assert removed == 1
    assert not (tmp_path / f"{readable.run_id}.json").exists()
    assert (tmp_path / f"{foreign_id}.json").exists()


def test_a_schema_one_record_is_listed_opened_and_ages_out_like_any_readable_run(tmp_path: Path) -> None:
    legacy_id = "20260301T000000000000Z-legacy"
    _write_record(tmp_path / f"{legacy_id}.json", legacy_id, version=1)
    newer = save_run(
        RunRecord(
            run_id="20260101T000000000000Z-newer",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="RootProgram",
        ),
        runs_dir=tmp_path,
    )

    scan = scan_runs(runs_dir=tmp_path)

    # The saved run is the newest by write order; the schema-one record has no
    # sequence and falls back to its run id, behind every sequenced record.
    assert [summary.run_id for summary in scan.summaries] == [newer.run_id, legacy_id]
    assert scan.skipped == ()
    legacy = load_run(legacy_id, runs_dir=tmp_path)
    assert legacy is not None
    assert legacy.project_tag == "RootProgram"
    assert legacy.targets == ()

    # It is readable, so cleanup keeps it; only the age cut can remove it.
    report = prune_unreadable_runs(runs_dir=tmp_path)
    assert report.removed == 0
    assert (tmp_path / f"{legacy_id}.json").exists()

    removed = prune_runs(tmp_path, limit=1)

    assert removed == 1
    assert not (tmp_path / f"{legacy_id}.json").exists()
    assert (tmp_path / f"{newer.run_id}.json").exists()


def test_prune_protects_a_newer_schema_record_until_forced(tmp_path: Path) -> None:
    protected_id = "20260301T000000000000Z-future"
    _write_record(tmp_path / f"{protected_id}.json", protected_id, version=RUN_RECORD_SCHEMA_VERSION + 1)

    report = prune_unreadable_runs(runs_dir=tmp_path)

    assert report.removed == 0
    assert report.protected == 1
    assert report.protected_run_ids == (protected_id,)
    assert (tmp_path / f"{protected_id}.json").exists()

    forced = prune_unreadable_runs(runs_dir=tmp_path, force=True)

    assert forced.removed == 1
    assert forced.protected == 0
    assert not (tmp_path / f"{protected_id}.json").exists()


@pytest.mark.parametrize("missing_field", ["run_id", "started_at", "finished_at", "project_tag", "targets"])
def test_a_current_record_without_a_required_field_is_unreadable(tmp_path: Path, missing_field: str) -> None:
    run_id = "20260201T000000000000Z-header"
    payload = _current_payload(run_id)
    payload.pop(missing_field)
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert scan.skipped[0].reason == "unreadable"
    assert missing_field in scan.skipped[0].detail
    assert load_run(run_id, runs_dir=tmp_path) is None


def test_a_header_only_current_record_is_not_a_successful_run(tmp_path: Path) -> None:
    run_id = "20260202T000000000000Z-header"
    (tmp_path / f"{run_id}.json").write_text(
        json.dumps({"schema_version": RUN_RECORD_SCHEMA_VERSION}),
        encoding="utf-8",
    )

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.reason for entry in scan.skipped] == ["unreadable"]


def test_a_record_without_a_finished_at_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260203T000000000000Z-unfinished"
    payload = _current_payload(run_id)
    payload.pop("finished_at")
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert scan.skipped[0].reason == "unreadable"
    assert "finished_at" in scan.skipped[0].detail
    assert load_run(run_id, runs_dir=tmp_path) is None


def test_a_record_with_an_empty_finished_at_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260204T000000000000Z-unfinished"
    payload = _current_payload(run_id)
    payload["finished_at"] = ""
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.reason for entry in scan.skipped] == ["unreadable"]
    assert "finished_at" in scan.skipped[0].detail


def test_a_record_without_a_project_tag_is_unreadable(tmp_path: Path) -> None:
    run_id = "20260205T000000000000Z-notag"
    payload = _current_payload(run_id)
    payload.pop("project_tag")
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.reason for entry in scan.skipped] == ["unreadable"]
    assert "project_tag" in scan.skipped[0].detail


def test_a_record_with_an_empty_project_tag_still_loads(tmp_path: Path) -> None:
    run_id = "20260206T000000000000Z-notag"
    payload = _current_payload(run_id)
    payload["project_tag"] = ""
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    record = load_run(run_id, runs_dir=tmp_path)

    assert record is not None
    assert record.project_tag == ""
    assert [summary.run_id for summary in scan_runs(runs_dir=tmp_path).summaries] == [run_id]


@pytest.mark.parametrize(
    ("field", "element"),
    [
        ("targets", "RootProgram"),
        ("failures", "root module could not be parsed"),
        ("project_analyzers", "variables"),
    ],
)
def test_a_bucket_with_a_non_object_element_is_unreadable(
    tmp_path: Path,
    field: str,
    element: str,
) -> None:
    run_id = f"20260207T000000000000Z-{field}"
    payload = _current_payload(run_id)
    payload[field] = [element]
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert scan.skipped[0].reason == "unreadable"
    assert f"{field!r} must contain only objects" in scan.skipped[0].detail
    assert load_run(run_id, runs_dir=tmp_path) is None


def test_a_nested_analyzer_bucket_with_a_non_object_element_is_unreadable(tmp_path: Path) -> None:
    """A lost analyzer element under a target hides findings one level down."""
    run_id = "20260207T000000000001Z-nested-analyzers"
    payload = _current_payload(run_id)
    payload["targets"] = [{"target_name": "Root", "analyzers": ["variables"]}]
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert "'targets[0].analyzers' must contain only objects" in scan.skipped[0].detail
    assert load_run(run_id, runs_dir=tmp_path) is None


def test_a_nested_findings_bucket_with_a_non_object_element_is_unreadable(tmp_path: Path) -> None:
    """A corrupt findings array must not load as a healthy run with fewer findings."""
    run_id = "20260207T000000000002Z-nested-findings"
    payload = _current_payload(run_id)
    payload["targets"] = [{"target_name": "Root", "analyzers": [{"key": "variables", "findings": ["bad"]}]}]
    (tmp_path / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_runs(runs_dir=tmp_path)

    assert scan.summaries == ()
    assert [entry.run_id for entry in scan.skipped] == [run_id]
    assert "'targets[0].analyzers[0].findings' must contain only objects" in scan.skipped[0].detail
    assert load_run(run_id, runs_dir=tmp_path) is None
