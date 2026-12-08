"""Headless CLI tests for run history: listing, showing, failures, and pruning."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from sattlint.application.checks import (
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    TargetLoadFailure,
)
from sattlint.application.findings import AnalysisFinding
from sattlint.cli.entry import run_cli
from sattlint.project.io import load_project
from sattlint.runs import (
    RunAnalyzerRecord,
    RunFailure,
    RunRecord,
    RunStatus,
    RunSummary,
    RunTargetRecord,
    list_runs,
    load_run,
    save_run,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_project(root: Path, *, targets: list[str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "programs").mkdir(exist_ok=True)
    resolved_targets = ["Demo"] if targets is None else targets
    project = root / "demo.slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(resolved_targets)}",
                'analyzers = ["variables"]',
                'mode = "official"',
                f"program_dir = {json.dumps((root / 'programs').as_posix())}",
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                "identstring = 15",
                "tagstring = 30",
                "string = 40",
                "linestring = 80",
                "maxstring = 140",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return project


def _project_scope(project: Path) -> str:
    return str(load_project(project).path)


def _record(
    *,
    run_id: str,
    project: str = "",
    started_at: str = "2026-01-01T00:00:00Z",
    status: RunStatus = "ok",
    failures: tuple[RunFailure, ...] = (),
    failure_message: str | None = None,
    finding: AnalysisFinding | None = None,
    report_kind: str | None = None,
) -> RunRecord:
    findings = () if finding is None else (finding,)
    return RunRecord(
        run_id=run_id,
        started_at=started_at,
        finished_at=started_at,
        project_tag="Demo",
        project_path=project,
        selected_analyzers=("variables",),
        output_lines=("Demo analyzed",),
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        issue_count=len(findings),
                        duration_ms=12.5,
                        findings=findings,
                        report_kind=report_kind,
                    ),
                ),
            ),
        ),
        status=status,
        failures=failures,
        failure_message=failure_message,
    )


def _fake_collect(result: ChecksRunResult) -> Callable[..., ChecksRunResult]:
    def _collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    return _collect


def test_runs_and_findings_report_the_same_finding_and_occurrence_counts(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    findings = tuple(
        AnalysisFinding(kind="unused", message=f"finding {index}", module_path=("Demo",)) for index in range(10)
    )
    repeated = findings[:5]
    record = save_run(
        RunRecord(
            run_id="",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            project_tag="Demo",
            selected_analyzers=("variables",),
            targets=(
                RunTargetRecord(
                    target_name="Demo",
                    is_library=False,
                    analyzers=(
                        RunAnalyzerRecord(
                            key="variables",
                            name="Variable issues",
                            status="completed",
                            findings=findings + repeated,
                        ),
                    ),
                ),
            ),
        )
    )

    code = run_cli(["runs", "show", record.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["finding_count"] == 10
    assert payload["run"]["occurrences"] == 15
    assert payload["run"]["issue_count"] == 15

    code = run_cli(["runs", "show", record.run_id])

    assert code == 0
    assert "Findings:  10 (15 occurrences)" in capsys.readouterr().out

    code = run_cli(["findings", "--run", record.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["findings"] == 10
    assert payload["summary"]["occurrences"] == 15
    assert len(payload["findings"]) == 10

    code = run_cli(["findings", "--run", record.run_id])

    assert code == 0
    text = capsys.readouterr().out
    assert "Findings: 10 (15 occurrences)" in text
    assert text.count("\u00d72") == 5


def test_runs_list_and_show_report_stored_runs(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    finding = AnalysisFinding(kind="unused", message="declared but never read", module_path=("Demo",))
    record = save_run(_record(run_id="", project=scope, finding=finding))

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "runs list"
    assert payload["project"] == scope
    assert payload["skipped_count"] == 0
    [run] = payload["runs"]
    assert run["run_id"] == record.run_id
    assert run["status"] == "ok"
    assert run["target_count"] == 1
    assert run["analyzer_count"] == 1
    assert run["finding_count"] == 1

    code = run_cli(["runs", "list", "--project", str(project)])

    assert code == 0
    text = capsys.readouterr().out
    assert record.run_id in text
    assert " ok " in text

    code = run_cli(["runs", "show", record.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "runs show"
    assert payload["run"]["run_id"] == record.run_id
    assert payload["selected_analyzers"] == ["variables"]
    assert payload["output_line_count"] == 1
    [analyzer] = payload["analyzers"]
    assert analyzer["key"] == "variables"
    assert analyzer["target"] == "Demo"
    assert analyzer["finding_count"] == 1
    assert analyzer["issue_count"] == 1
    assert analyzer["duration_ms"] == 12.5
    assert payload["failures"] == []
    assert payload["failure_reason"] == ""


def test_runs_show_exposes_the_stored_analyzer_report_kind(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    record = save_run(_record(run_id="", project=_project_scope(project), report_kind="SampleReport"))

    code = run_cli(["runs", "show", record.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    [analyzer] = payload["analyzers"]
    assert analyzer["report_kind"] == "SampleReport"


def test_runs_list_verify_reports_a_corrupt_record_with_a_valid_sidecar(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    record = save_run(_record(run_id="", project=_project_scope(project)))
    (tmp_path / "cache" / "runs" / f"{record.run_id}.json").write_text("not json", encoding="utf-8")

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    fast = json.loads(capsys.readouterr().out)
    assert fast["skipped_count"] == 0
    assert [run["run_id"] for run in fast["runs"]] == [record.run_id]

    code = run_cli(["runs", "list", "--project", str(project), "--verify", "--format", "json"])

    assert code == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["runs"] == []
    assert verified["skipped_count"] == 1
    assert verified["skipped"][0]["run_id"] == record.run_id
    assert verified["skipped"][0]["reason"] == "unreadable"
    assert verified["skipped"][0]["project_path"] == _project_scope(project)


def test_runs_list_scopes_to_the_project(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    other = _write_project(tmp_path / "other")
    mine = save_run(_record(run_id="", project=_project_scope(project)))
    theirs = save_run(_record(run_id="", project=_project_scope(other)))

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in payload["runs"]] == [mine.run_id]
    assert theirs.run_id not in {run["run_id"] for run in payload["runs"]}


def test_latest_findings_refuse_a_newer_failed_run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    success = save_run(
        _record(
            run_id="20200101T000000000000Z-ok",
            project=scope,
            finding=AnalysisFinding(kind="unused", message="old finding", module_path=("Demo",)),
        )
    )
    failed = save_run(
        _record(
            run_id="20990101T000000000000Z-failed",
            project=scope,
            status="failed",
            failures=(RunFailure(kind="target", message="root failed", target="Demo"),),
            failure_message="Analysis stopped because 1 target could not be loaded.",
        )
    )

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    payload = json.loads(captured.err)
    assert payload["error"]["code"] == "run_failed"
    assert failed.run_id in payload["error"]["message"]
    assert success.run_id not in payload["error"]["message"]

    code = run_cli(["findings", "--project", str(project), "--run", success.run_id, "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == success.run_id


def test_runs_list_and_show_report_a_failed_run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    failed = save_run(
        _record(
            run_id="20990101T000000000000Z-failed",
            project=scope,
            status="failed",
            failures=(
                RunFailure(
                    kind="target",
                    message="root module could not be parsed",
                    target="Demo",
                    path="/work/programs/Demo.s",
                    line=12,
                ),
            ),
            failure_message="Analysis stopped because 1 target could not be loaded.",
        )
    )

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    [run] = json.loads(capsys.readouterr().out)["runs"]
    assert run["run_id"] == failed.run_id
    assert run["status"] == "failed"
    assert run["failure_count"] == 1

    code = run_cli(["runs", "show", "latest", "--project", str(project)])

    assert code == 0
    text = capsys.readouterr().out
    assert failed.run_id in text
    assert "Status:    failed" in text
    assert "root module could not be parsed" in text


def test_a_failed_analysis_is_recorded_and_becomes_latest(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    result = ChecksRunResult(
        output_lines=("Demo: root failed",),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="root failed"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    capsys.readouterr()

    newest = list_runs()[0]
    assert newest.project_path == scope
    assert newest.status == "failed"
    assert newest.failure_count == 1

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "run_failed"
    assert newest.run_id in payload["error"]["message"]


def test_a_failed_analysis_publishes_the_id_of_its_stored_failure_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    result = ChecksRunResult(
        output_lines=("Demo: root failed",),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="root failed"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))
    run_id_file = tmp_path / "run.id"

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            "json",
            "--run-id-file",
            str(run_id_file),
        ]
    )

    assert code == 2
    capsys.readouterr()
    stored_id = run_id_file.read_text(encoding="utf-8").strip()
    assert stored_id
    record = load_run(stored_id)
    assert record is not None
    assert record.status == "failed"
    assert [summary.run_id for summary in list_runs()] == [stored_id]


def test_a_partial_analysis_is_recorded_as_failed_and_latest_refuses_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project", targets=["Demo", "Other"])
    previous = save_run(_record(run_id="20200101T000000000000Z-ok", project=_project_scope(project)))
    finding = AnalysisFinding(kind="unused", message="declared but never read", module_path=("Demo",))
    result = ChecksRunResult(
        output_lines=("Demo analyzed", "Other: root failed"),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(finding,),
                    ),
                ),
            ),
        ),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Other", message="root failed"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert payload["failed_targets"] == 1
    assert [entry["target"] for entry in payload["failures"]] == ["Other"]
    assert [entry["module"] for entry in payload["findings"]] == ["Demo"]

    # The partial attempt is stored as failed, so `latest` names the attempt
    # that just ran instead of serving the older complete run.
    newest = list_runs()[0]
    assert newest.run_id != previous.run_id
    assert newest.status == "failed"
    assert newest.failure_count == 1

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "run_failed"
    assert newest.run_id in error["error"]["message"]
    assert "Other" in error["error"]["message"]

    # A later successful run resolves normally again.
    success = save_run(_record(run_id="20990101T000000000000Z-after", project=_project_scope(project)))
    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == success.run_id


def test_analyze_payload_reports_a_completed_run_status(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    result = ChecksRunResult(
        output_lines=("Demo analyzed",),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(ChecksAnalyzerResult(key="variables", name="Variable issues", status="completed"),),
            ),
        ),
        selected_analyzers=("variables",),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_runs_list_reports_a_record_with_an_unknown_schema(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    readable = save_run(_record(run_id="20200101T000000000000Z-ok", project=scope))
    unknown = "20990101T000000000000Z-new"
    (tmp_path / "cache" / "runs" / f"{unknown}.json").write_text(
        json.dumps({"schema_version": 999, "run_id": unknown, "project_path": scope}),
        encoding="utf-8",
    )

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in payload["runs"]] == [readable.run_id]
    assert payload["skipped_count"] == 1
    assert payload["skipped"][0]["run_id"] == unknown
    assert payload["skipped"][0]["reason"] == "unknown_schema"

    code = run_cli(["runs", "list", "--project", str(project)])

    assert code == 0
    text = capsys.readouterr().out
    assert "Skipped: 1 record(s)" in text
    assert unknown in text

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "run_unreadable"
    assert unknown in payload["error"]["message"]


def test_latest_findings_refuse_a_run_listed_from_a_legacy_sidecar_but_unreadable(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    readable = save_run(_record(run_id="20200101T000000000000Z-ok", project=scope))
    unknown = "20990101T000000000000Z-new"
    runs_dir = tmp_path / "cache" / "runs"
    (runs_dir / f"{unknown}.json").write_text(
        json.dumps({"schema_version": 999, "run_id": unknown, "project_path": scope}),
        encoding="utf-8",
    )
    summary = RunSummary(
        run_id=unknown,
        started_at="2099-01-01T00:00:00Z",
        finished_at="2099-01-01T00:00:00Z",
        project_tag="Demo",
        target_count=1,
        analyzer_count=1,
        issue_count=0,
        cancelled=False,
        project_path=scope,
        sequence=2,
    )
    (runs_dir / f"{unknown}.summary").write_text(json.dumps(summary.to_dict()), encoding="utf-8")

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    # A versionless sidecar lists the newer record; opening it is what fails.
    assert [run["run_id"] for run in payload["runs"]] == [unknown, readable.run_id]
    assert payload["skipped_count"] == 0

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "run_unreadable"
    assert unknown in payload["error"]["message"]

    code = run_cli(["runs", "prune", "--force", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert payload["protected"] == 0
    assert payload["removed_run_ids"] == [unknown]

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == readable.run_id


def test_runs_prune_removes_only_unreadable_records_until_keep_is_given(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    runs_dir = tmp_path / "cache" / "runs"
    project = _write_project(tmp_path / "project")
    scope = _project_scope(project)
    first = save_run(_record(run_id="20200101T000000000000Z-aaa", project=scope))
    second = save_run(_record(run_id="20200102T000000000000Z-bbb", project=scope))
    (runs_dir / "20990101T000000000000Z-new.json").write_text(
        json.dumps({"schema_version": 999, "run_id": "20990101T000000000000Z-new"}),
        encoding="utf-8",
    )
    (runs_dir / "20990102T000000000000Z-broken.json").write_text("not json", encoding="utf-8")

    code = run_cli(["runs", "prune", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert payload["unreadable"] == 1
    assert payload["protected"] == 1
    assert payload["over_limit"] == 0
    assert payload["kept"] == 2
    assert payload["removed_run_ids"] == ["20990102T000000000000Z-broken"]
    assert {summary.run_id for summary in list_runs()} == {first.run_id, second.run_id}
    assert (runs_dir / "20990101T000000000000Z-new.json").exists()

    code = run_cli(["runs", "prune", "--force", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert payload["protected"] == 0
    assert not (runs_dir / "20990101T000000000000Z-new.json").exists()

    code = run_cli(["runs", "prune", "--project", str(project), "--keep", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert payload["unreadable"] == 0
    assert payload["over_limit"] == 1
    assert payload["kept"] == 1
    assert [summary.run_id for summary in list_runs()] == [second.run_id]


def test_runs_prune_keep_is_scoped_to_the_selected_project(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project_a = _write_project(tmp_path / "a")
    project_b = _write_project(tmp_path / "b")
    scope_a = _project_scope(project_a)
    scope_b = _project_scope(project_b)
    old_a = save_run(_record(run_id="20200101T000000000000Z-a1", project=scope_a))
    old_b = save_run(_record(run_id="20200102T000000000000Z-b1", project=scope_b))
    new_a = save_run(_record(run_id="20200103T000000000000Z-a2", project=scope_a))
    new_b = save_run(_record(run_id="20200104T000000000000Z-b2", project=scope_b))

    code = run_cli(["runs", "prune", "--project", str(project_a), "--keep", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert payload["over_limit"] == 1
    assert payload["kept"] == 1
    assert payload["removed_run_ids"] == [old_a.run_id]
    assert [summary.run_id for summary in list_runs()] == [new_b.run_id, new_a.run_id, old_b.run_id]


def test_runs_prune_keep_discovers_the_project_from_the_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project_a = _write_project(tmp_path / "a")
    project_b = _write_project(tmp_path / "b")
    scope_a = _project_scope(project_a)
    scope_b = _project_scope(project_b)
    old_a = save_run(_record(run_id="20200101T000000000000Z-a1", project=scope_a))
    old_b = save_run(_record(run_id="20200102T000000000000Z-b1", project=scope_b))
    new_a = save_run(_record(run_id="20200103T000000000000Z-a2", project=scope_a))
    new_b = save_run(_record(run_id="20200104T000000000000Z-b2", project=scope_b))
    monkeypatch.chdir(project_a.parent)

    code = run_cli(["runs", "prune", "--keep", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed_run_ids"] == [old_a.run_id]
    assert [summary.run_id for summary in list_runs()] == [new_b.run_id, new_a.run_id, old_b.run_id]


def test_runs_prune_all_projects_applies_the_cut_globally(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project_a = _write_project(tmp_path / "a")
    project_b = _write_project(tmp_path / "b")
    scope_a = _project_scope(project_a)
    scope_b = _project_scope(project_b)
    old_a = save_run(_record(run_id="20200101T000000000000Z-a1", project=scope_a))
    old_b = save_run(_record(run_id="20200102T000000000000Z-b1", project=scope_b))
    new_a = save_run(_record(run_id="20200103T000000000000Z-a2", project=scope_a))
    new_b = save_run(_record(run_id="20200104T000000000000Z-b2", project=scope_b))

    code = run_cli(["runs", "prune", "--all-projects", "--keep", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 3
    assert payload["over_limit"] == 3
    assert payload["kept"] == 1
    assert set(payload["removed_run_ids"]) == {old_a.run_id, old_b.run_id, new_a.run_id}
    assert [summary.run_id for summary in list_runs()] == [new_b.run_id]


def test_runs_prune_scope_still_removes_unreadable_records_globally(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project_a = _write_project(tmp_path / "a")
    project_b = _write_project(tmp_path / "b")
    scope_a = _project_scope(project_a)
    scope_b = _project_scope(project_b)
    old_a = save_run(_record(run_id="20200101T000000000000Z-a1", project=scope_a))
    new_a = save_run(_record(run_id="20200103T000000000000Z-a2", project=scope_a))
    kept_b = save_run(_record(run_id="20200102T000000000000Z-b1", project=scope_b))
    unknown = "20990101T000000000000Z-new"
    (tmp_path / "cache" / "runs" / f"{unknown}.json").write_text(
        json.dumps({"schema_version": 999, "run_id": unknown}),
        encoding="utf-8",
    )

    code = run_cli(["runs", "prune", "--project", str(project_a), "--keep", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["unreadable"] == 0
    assert payload["protected"] == 1
    assert payload["over_limit"] == 1
    assert payload["removed_run_ids"] == [old_a.run_id]
    assert [summary.run_id for summary in list_runs()] == [kept_b.run_id, new_a.run_id]


def test_runs_prune_keep_without_a_project_is_refused(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = save_run(_record(run_id="20200101T000000000000Z-aaa", project="/work/demo.slproj"))

    code = run_cli(["runs", "prune", "--keep", "1", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_not_found"
    assert [summary.run_id for summary in list_runs()] == [record.run_id]


def test_runs_prune_prints_a_human_summary(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    save_run(_record(run_id="20200101T000000000000Z-aaa"))
    (tmp_path / "cache" / "runs" / "20990101T000000000000Z-new.json").write_text("not json", encoding="utf-8")

    code = run_cli(["runs", "prune"])

    assert code == 0
    text = capsys.readouterr().out
    assert "Removed: 1 run record(s)" in text
    assert "Kept: 1 readable run record(s)" in text


def test_a_real_failed_analysis_is_stored_and_latest_refuses_it(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path / "project", targets=["Missing"])

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    capsys.readouterr()

    code = run_cli(["runs", "list", "--project", str(project), "--format", "json"])

    assert code == 0
    runs = json.loads(capsys.readouterr().out)["runs"]
    assert runs and runs[0]["status"] == "failed"

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "run_failed"
