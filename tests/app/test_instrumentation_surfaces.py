"""Profile events carry stage timings and counters for inspect, review, and checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from sattlint.application.checks import collect_run_checks_result
from sattlint.change_review import generate_change_review
from sattlint.cli.entry import run_cli
from sattlint.core import profiling as profiling_module
from tests.helpers.equivalence_harness import config_for_project, write_equivalence_project

pytestmark = pytest.mark.unit


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


def _events(path: Path) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        events.append(_mapping(json.loads(line)))
    return events


def _payload(event: dict[str, object]) -> dict[str, object]:
    return _mapping(event["payload"])


def _profile_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "profile" / "profile.jsonl"
    monkeypatch.setenv("SATTLINT_PROFILE", "1")
    monkeypatch.setattr(profiling_module, "profiling_log_path", lambda: path)
    return path


def test_inspect_profile_emits_stage_timings_and_counters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = write_equivalence_project(tmp_path / "project")
    profile_path = _profile_file(monkeypatch, tmp_path)

    code = run_cli(
        [
            "inspect",
            "modules",
            "--project",
            str(project.project_file),
            "--target",
            project.program_target,
            "--limit",
            "1",
            "--format",
            "json",
        ]
    )

    assert code == 0
    capsys.readouterr()
    events = _events(profile_path)
    inspect_events = [event for event in events if event.get("operation") == "inspect"]
    assert len(inspect_events) == 1
    event = inspect_events[0]
    assert event.get("target_name") == project.program_target
    payload = _payload(event)
    assert payload["command"] == "inspect modules"
    stages = _mapping(payload["stage_timings_ms"])
    assert {
        "load",
        "parser_load",
        "validate",
        "index",
        "cache_manifest",
        "snapshot_query_build",
        "references_on_build",
        "query",
        "artifact_write",
        "ast_cache_decode",
        "ast_cache_freeze",
    } <= set(stages)
    counters = _mapping(payload["counters"])
    assert {
        "files_hashed",
        "bytes_hashed",
        "entries_stated",
        "root_listings",
        "sidecar_reads",
        "report_probes",
        "ast_cache_hits",
        "ast_cache_misses",
        "ast_cache_saves",
        "ast_decode_ms",
        "ast_freeze_ms",
        "parser_cache_enabled",
        "parser_cache_disabled_reason",
    } <= set(counters)


def test_inspect_calls_profile_uses_the_references_off_build_stage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = write_equivalence_project(tmp_path / "project")
    profile_path = _profile_file(monkeypatch, tmp_path)

    code = run_cli(
        [
            "inspect",
            "calls",
            "--project",
            str(project.project_file),
            "--target",
            project.program_target,
            "--name",
            "ABS",
            "--format",
            "json",
        ]
    )

    assert code == 0
    capsys.readouterr()
    events = _events(profile_path)
    inspect_events = [event for event in events if event.get("operation") == "inspect"]
    assert len(inspect_events) == 1
    payload = _payload(inspect_events[0])
    stages = _mapping(payload["stage_timings_ms"])
    assert "references_off_build" in stages
    assert "references_on_build" not in stages


def test_review_profile_emits_all_stages_and_counters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project = write_equivalence_project(tmp_path / "project")
    profile_path = _profile_file(monkeypatch, tmp_path)
    cfg = config_for_project(project)

    result = generate_change_review(cfg, project.program_target, output_dir=tmp_path / "out")

    assert result.html_path.is_file()
    events = _events(profile_path)
    review_events = [event for event in events if event.get("operation") == "review"]
    assert len(review_events) == 1
    event = review_events[0]
    assert event.get("target_name") == project.program_target
    payload = _payload(event)
    stages = _mapping(payload["stage_timings_ms"])
    assert {
        "load",
        "parser_load",
        "validate",
        "index",
        "snapshot_query_build",
        "references_off_build",
        "references_on_build",
        "code_model",
        "diff",
        "relevance",
        "artifact_write",
        "ast_cache_decode",
        "ast_cache_freeze",
    } <= set(stages)
    counters = _mapping(payload["counters"])
    assert "entries_stated" in counters
    assert "parser_cache_enabled" in counters


def test_checks_profile_carries_load_counters_and_analyzer_phase_timings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project = write_equivalence_project(tmp_path / "project")
    profile_path = _profile_file(monkeypatch, tmp_path)
    cfg = config_for_project(project)

    result = collect_run_checks_result(
        cfg,
        ["variables", "datatype-fields"],
        use_cache=False,
        persist_run=False,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
        report_detail="none",
    )

    assert not result.failures
    targets = [target for target in result.targets if not target.is_pseudo]
    assert targets
    assert all(target.counters is not None for target in targets)
    events = _events(profile_path)
    checks_events = [event for event in events if event.get("operation") == "checks"]
    assert len(checks_events) == len(targets)
    payload = _payload(checks_events[0])
    counters = _mapping(payload["counters"])
    assert "entries_stated" in counters
    assert "parser_cache_enabled" in counters
    phase_timings = _mapping(payload["analyzer_phase_timings_ms"])
    assert "variables" in phase_timings
