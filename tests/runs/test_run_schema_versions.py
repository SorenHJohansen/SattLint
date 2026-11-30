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


def test_a_schema_one_record_is_listed_opened_and_kept_by_retention(tmp_path: Path) -> None:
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

    assert [summary.run_id for summary in scan.summaries] == [legacy_id, newer.run_id]
    assert scan.skipped == ()
    legacy = load_run(legacy_id, runs_dir=tmp_path)
    assert legacy is not None
    assert legacy.project_tag == "RootProgram"
    assert legacy.targets == ()

    removed = prune_runs(tmp_path, limit=1)

    assert removed == 1
    assert (tmp_path / f"{legacy_id}.json").exists()
    assert not (tmp_path / f"{newer.run_id}.json").exists()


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


@pytest.mark.parametrize("missing_field", ["run_id", "started_at", "targets"])
def test_a_current_record_without_a_required_field_is_unreadable(tmp_path: Path, missing_field: str) -> None:
    run_id = "20260201T000000000000Z-header"
    payload: dict[str, object] = {
        "schema_version": RUN_RECORD_SCHEMA_VERSION,
        "run_id": run_id,
        "started_at": "2026-02-01T00:00:00Z",
        "targets": [],
    }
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
