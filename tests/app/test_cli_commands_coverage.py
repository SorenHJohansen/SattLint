# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Behavior coverage for headless command dispatch, payloads, and error paths.

The module targets the project, analyze-admission, baseline, review, and stored
run command seams directly so each guard is exercised through its observable
result rather than by calling it for execution alone.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from sattlint.application import change_review as change_review_application
from sattlint.application.checks import (
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    TargetCompleteness,
    TargetLoadFailure,
)
from sattlint.application.findings import AnalysisFinding, Severity
from sattlint.cli import _findings as findings_module
from sattlint.cli import commands as commands_module
from sattlint.cli._findings import flat_findings
from sattlint.cli._output import CliError
from sattlint.cli._payloads import AnalyzePayload
from sattlint.cli.entry import run_cli
from sattlint.config.types import ConfigDict
from sattlint.project import io as project_io_module
from sattlint.project.support import TargetLoadError
from sattlint.runs import (
    BASELINE_FILENAME,
    Baseline,
    BaselineEntry,
    BaselineWriteError,
    RunAnalyzerRecord,
    RunFailure,
    RunRecord,
    RunScan,
    RunStatus,
    RunSummary,
    RunTargetRecord,
    SkippedRun,
    list_runs,
    load_run,
    save_baseline,
    save_run,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_project(
    tmp_path: Path,
    *,
    filename: str = "demo.slproj",
    targets: list[str] | None = None,
    analyzers: list[str] | None = None,
) -> Path:
    (tmp_path / "programs").mkdir(exist_ok=True)
    project = tmp_path / filename
    resolved_targets = ["Demo"] if targets is None else targets
    resolved_analyzers = ["variables"] if analyzers is None else analyzers
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(resolved_targets)}",
                f"analyzers = {json.dumps(resolved_analyzers)}",
                'mode = "official"',
                f"program_dir = {json.dumps((tmp_path / 'programs').as_posix())}",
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
    return project.resolve()


def _finding(
    *,
    module_path: tuple[str, ...] = ("Demo", "A"),
    kind: str = "unused",
    message: str = "declared but never read",
    severity: Severity | None = "warning",
    file: str | None = None,
    line: int | None = None,
    column: int | None = None,
    end_line: int | None = None,
    site: str | None = None,
    explanation: str | None = None,
    suggestion: str | None = None,
) -> AnalysisFinding:
    data = {} if site is None else {"site": site}
    return AnalysisFinding(
        kind=kind,
        message=message,
        module_path=module_path,
        severity=severity,
        file=file,
        line=line,
        column=column,
        end_line=end_line,
        explanation=explanation,
        suggestion=suggestion,
        data=data,
    )


def _analyzer(
    *,
    key: str = "variables",
    name: str = "Variable issues",
    status: str = "completed",
    findings: tuple[AnalysisFinding, ...] = (),
    skip_reason: str | None = None,
    summary: str | None = None,
) -> RunAnalyzerRecord:
    return RunAnalyzerRecord(
        key=key,
        name=name,
        status=status,
        findings=findings,
        skip_reason=skip_reason,
        summary=summary,
    )


def _record(
    *,
    run_id: str,
    project_path: str = "",
    analyzers: tuple[RunAnalyzerRecord, ...] | None = None,
    project_analyzers: tuple[RunAnalyzerRecord, ...] = (),
    findings: tuple[AnalysisFinding, ...] = (),
    status: RunStatus = "ok",
    failures: tuple[RunFailure, ...] = (),
    failure_message: str | None = None,
    cancelled: bool = False,
    truncated: bool = False,
    truncation_note: str | None = None,
    output_lines: tuple[str, ...] = (),
) -> RunRecord:
    resolved_analyzers = (_analyzer(findings=findings),) if analyzers is None else analyzers
    return RunRecord(
        run_id=run_id,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path=project_path,
        selected_analyzers=("variables",),
        cancelled=cancelled,
        targets=(RunTargetRecord(target_name="Demo", is_library=False, analyzers=resolved_analyzers),),
        project_analyzers=project_analyzers,
        output_lines=output_lines,
        truncated=truncated,
        truncation_note=truncation_note,
        status=status,
        failures=failures,
        failure_message=failure_message,
    )


def _checks_result(*findings: AnalysisFinding) -> ChecksRunResult:
    return ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=tuple(findings),
                    ),
                ),
            ),
        ),
        selected_analyzers=("variables",),
        run_id="run-analyze",
    )


def _fake_collect(result: ChecksRunResult) -> Callable[..., ChecksRunResult]:
    def _collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    return _collect


def _install_runs(monkeypatch: pytest.MonkeyPatch, *records: RunRecord) -> None:
    summaries = tuple(RunSummary.from_record(record) for record in records)
    by_id = {record.run_id: record for record in records}
    monkeypatch.setattr(findings_module, "list_runs", lambda: summaries)

    def _load(run_id: str) -> RunRecord | None:
        return by_id.get(run_id)

    monkeypatch.setattr(findings_module, "load_run", _load)


def test_project_show_reports_ambiguous_discovery(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _write_project(tmp_path, filename="one.slproj")
    _write_project(tmp_path, filename="two.slproj")

    code = run_cli(["project", "show", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_ambiguous"
    assert {Path(candidate).name for candidate in payload["error"]["details"]["candidates"]} == {
        "one.slproj",
        "two.slproj",
    }


def test_runs_list_reports_ambiguous_discovery(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _write_project(tmp_path, filename="one.slproj")
    _write_project(tmp_path, filename="two.slproj")

    code = run_cli(["runs", "list", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_ambiguous"


def test_analysis_text_renders_defaults_and_nested_values() -> None:
    assert commands_module._analysis_text({}) == ["Analysis: (defaults)"]
    assert commands_module._display_value({"beta": {"nested": 2}, "alpha": 1}) == "alpha=1, beta=nested=2"


def test_sarif_project_root_falls_back_from_the_project_to_the_run() -> None:
    assert commands_module._sarif_project_root({"project": {"path": "/work/demo.slproj"}}) == Path("/work")
    assert commands_module._sarif_project_root({"project": {"path": ""}}) is None
    assert commands_module._sarif_project_root({"run": {"project_path": "/work/run.slproj"}}) == Path("/work")
    assert commands_module._sarif_project_root({"run": {"project_path": ""}}) is None
    assert commands_module._sarif_project_root({"project": {"path": 3}, "run": "not-a-mapping"}) is None


def test_discard_output_file_ignores_a_path_that_cannot_be_resolved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "findings.json"
    artifact.write_text('{"stale": true}', encoding="utf-8")
    real_resolve = Path.resolve

    def _resolve(path: Path, strict: bool = False) -> Path:
        if path.name == "findings.json":
            raise OSError("cannot resolve")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", _resolve)

    commands_module._discard_output_file(
        commands_module._OutputOptions(output_format="json", output=artifact, quiet=False)
    )

    assert artifact.read_text(encoding="utf-8") == '{"stale": true}'


def test_project_init_rejects_a_directory_named_like_a_project_file(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    target = tmp_path / "bundle.slproj"
    target.mkdir()

    code = run_cli(["project", "init", str(target), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_path_invalid"
    assert "directory" in payload["error"]["message"]


def test_project_init_reports_a_write_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    def _explode(_path: Path, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(commands_module, "init_project", _explode)

    code = run_cli(["project", "init", str(tmp_path / "new-project"), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_write_failed"
    assert "disk full" in payload["error"]["message"]


@pytest.mark.parametrize(
    ("error_type", "expected_code"),
    [
        (FileNotFoundError, "project_not_found"),
        (ValueError, "project_invalid"),
    ],
)
def test_project_migrate_maps_file_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    error_type: type[OSError] | type[ValueError],
    expected_code: str,
) -> None:
    project = _write_project(tmp_path)

    def _fail(_path: Path) -> None:
        raise error_type("migration failed")

    monkeypatch.setattr(project_io_module, "migrate_project", _fail)

    code = run_cli(["project", "migrate", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == expected_code


def test_analyze_target_filter_selects_a_configured_target_once(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path, targets=["Demo", "Other"])
    seen: dict[str, ConfigDict] = {}

    def _collect(cfg: ConfigDict, _keys: object, **_kwargs: object) -> ChecksRunResult:
        seen["cfg"] = cfg
        return _checks_result(_finding())

    monkeypatch.setattr(commands_module, "collect_checks_result", _collect)

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--target",
            "demo",
            "--target",
            "DEMO",
            "--format",
            "json",
            "--fail-on",
            "none",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"]["targets"] == ["Demo"]
    assert seen["cfg"]["analyzed_programs_and_libraries"] == ["Demo"]


def test_analyze_target_load_error_records_a_failed_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)

    def _raise(*_args: object, **_kwargs: object) -> ChecksRunResult:
        raise TargetLoadError("Demo", resolved=[], missing=["Demo.s"])

    monkeypatch.setattr(commands_module, "collect_checks_result", _raise)

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "target_load_failed"

    [stored] = list_runs()
    assert stored.status == "failed"
    assert stored.project_path == str(project)
    loaded = load_run(stored.run_id)
    assert loaded is not None
    assert loaded.project_tag == "Demo"
    assert loaded.failure_message


def test_analyze_target_load_error_without_saving_leaves_history_empty(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)

    def _raise(*_args: object, **_kwargs: object) -> ChecksRunResult:
        raise TargetLoadError("Demo", resolved=[], missing=["Demo.s"])

    monkeypatch.setattr(commands_module, "collect_checks_result", _raise)

    code = run_cli(["analyze", "--project", str(project), "--no-save", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "target_load_failed"
    assert list_runs() == ()


def test_baseline_diff_reports_a_moved_finding(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    record = _record(
        run_id="20200101T000000000000Z-moved",
        project_path=str(project),
        findings=(_finding(file=str(tmp_path / "programs" / "Demo.s"), line=20),),
    )
    [flat] = flat_findings(record)
    entry = BaselineEntry(
        identity=flat.id,
        analyzer=flat.analyzer_key,
        kind=flat.finding.kind,
        severity=flat.severity,
        module_path=flat.module_path,
        file="programs/Demo.s",
        line=12,
        message=flat.finding.message,
    )
    save_baseline(
        Baseline.create([entry], generated_by="sattlint test", created="2026-01-01T00:00:00.000Z"),
        project.parent / BASELINE_FILENAME,
    )
    _install_runs(monkeypatch, record)

    code = run_cli(
        [
            "baseline",
            "diff",
            "--project",
            str(project),
            "--run",
            record.run_id,
            "--path",
            str(project.parent / BASELINE_FILENAME),
            "--format",
            "json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    block = payload["baseline"]
    assert block["moved"] == 1
    [reported] = block["entries"]
    assert reported["status"] == "moved"
    assert reported["previous_file"] == "programs/Demo.s"
    assert reported["previous_line"] == 12


def test_baseline_path_rejects_a_blank_value(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    record = _record(run_id="20200101T000000000000Z-blank", project_path=str(project))
    _install_runs(monkeypatch, record)

    code = run_cli(
        ["baseline", "diff", "--project", str(project), "--run", record.run_id, "--path", "", "--format", "json"]
    )

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "usage_error"
    assert payload["error"]["message"] == "--path must not be empty."


def test_baseline_target_path_rejects_a_blank_value_below_the_parser() -> None:
    args = argparse.Namespace(path="", run="run-1", project=None)

    with pytest.raises(CliError) as error:
        commands_module._baseline_target_path(args, Path("/work"))

    assert error.value.code == "usage_error"
    assert error.value.message == "--path must not be empty."


def test_baseline_path_needs_a_project_scope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _record(run_id="20200101T000000000000Z-scopeless")
    _install_runs(monkeypatch, record)

    code = run_cli(["baseline", "diff", "--run", record.run_id, "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_not_found"
    assert "--project PATH or --path PATH" in payload["error"]["message"]


@pytest.mark.parametrize(
    ("error_type", "expected_code"),
    [
        (change_review_application.ChangeReviewNoTargetsError, "no_targets"),
        (change_review_application.ChangeReviewOutputError, "review_output_dir"),
        (change_review_application.ChangeReviewError, "review_failed"),
    ],
)
def test_review_maps_application_errors_to_cli_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    error_type: type[change_review_application.ChangeReviewError],
    expected_code: str,
) -> None:
    project = _write_project(tmp_path)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise error_type("review could not run")

    monkeypatch.setattr(change_review_application, "run_change_review", _fail)

    code = run_cli(["review", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == expected_code


def test_review_reports_an_unusable_output_path(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    real_resolve = Path.resolve

    def _resolve(path: Path, strict: bool = False) -> Path:
        if path.name == "explode":
            raise RuntimeError("cannot resolve")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", _resolve)

    code = run_cli(["review", "--project", str(project), "--output-dir", str(tmp_path / "explode"), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "review_output_dir"
    assert "is not usable" in payload["error"]["message"]


def test_baseline_update_reports_a_write_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    record = _record(run_id="20200101T000000000000Z-write", project_path=str(project))
    _install_runs(monkeypatch, record)

    def _fail(_baseline: Baseline, _path: str | Path) -> Path:
        raise BaselineWriteError("disk full")

    monkeypatch.setattr(commands_module, "save_baseline", _fail)

    code = run_cli(["baseline", "update", "--project", str(project), "--run", record.run_id, "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "baseline_write_failed"
    assert payload["error"]["details"]["path"] == str(project.parent / BASELINE_FILENAME)


def test_runs_list_limit_caps_unscoped_history(capsys: pytest.CaptureFixture[str]) -> None:
    save_run(_record(run_id="20200101T000000000000Z-aaa"))
    newer = save_run(_record(run_id="20200102T000000000000Z-bbb"))

    code = run_cli(["runs", "list", "--limit", "1", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"] == ""
    assert [run["run_id"] for run in payload["runs"]] == [newer.run_id]


def test_runs_show_rejects_an_empty_selector() -> None:
    # The entry validator normally rejects this before dispatch; the command
    # keeps its own guard for direct callers.
    args = argparse.Namespace(run_id="", project=None, format="json", output=None, quiet=False)

    with pytest.raises(CliError) as error:
        commands_module.command_runs_show(args)

    assert error.value.code == "run_invalid"
    assert "Run selector is empty" in error.value.message


def test_runs_show_reports_cancelled_and_truncated_records(capsys: pytest.CaptureFixture[str]) -> None:
    cancelled = save_run(_record(run_id="20200101T000000000000Z-cancelled", cancelled=True))

    code = run_cli(["runs", "show", cancelled.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["cancelled"] is True
    assert payload["failure_reason"] == "the run was cancelled"

    code = run_cli(["runs", "show", cancelled.run_id])
    text = capsys.readouterr().out
    assert "Cancelled: yes" in text
    assert "Reason:    the run was cancelled" in text

    truncated = save_run(
        _record(
            run_id="20200102T000000000000Z-truncated",
            truncated=True,
            truncation_note="kept 3 of 9 lines",
        )
    )

    code = run_cli(["runs", "show", truncated.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["truncated"] is True
    assert payload["truncation_note"] == "kept 3 of 9 lines"

    code = run_cli(["runs", "show", truncated.run_id])
    assert "Record:    truncated (kept 3 of 9 lines)" in capsys.readouterr().out


def test_runs_show_names_failed_analyzers_and_missing_detail(capsys: pytest.CaptureFixture[str]) -> None:
    analyzers = tuple(
        _analyzer(key=f"check-{index}", name=f"Analyzer {index}", status="failed", summary="boom") for index in range(4)
    )
    failed = save_run(_record(run_id="20200101T000000000000Z-analyzers", analyzers=analyzers))

    code = run_cli(["runs", "show", failed.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["failure_reason"] == "4 analyzer(s) failed: Analyzer 0, Analyzer 1, Analyzer 2, and 1 more"
    assert payload["run"]["status"] == "failed"

    blank = save_run(_record(run_id="20200102T000000000000Z-blank", status="failed"))

    code = run_cli(["runs", "show", blank.run_id, "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["failure_reason"] == "no detail was recorded"


def test_runs_show_uses_the_first_stored_failure_as_the_reason(capsys: pytest.CaptureFixture[str]) -> None:
    record = save_run(
        _record(
            run_id="20200101T000000000000Z-failure",
            status="failed",
            failures=(RunFailure(kind="target", message="root failed.", target="Demo"),),
        )
    )

    code = run_cli(["runs", "show", record.run_id, "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["failure_reason"] == "root failed"


def test_runs_show_renders_failure_and_analyzer_detail(capsys: pytest.CaptureFixture[str]) -> None:
    analyzers = (
        _analyzer(key="variables", name="Variable issues", status="failed", summary="variables exploded"),
        _analyzer(key="icf", name="ICF configuration", status="skipped", skip_reason="not selected"),
    )
    record = save_run(
        _record(
            run_id="20200101T000000000000Z-detail",
            status="failed",
            analyzers=analyzers,
            failures=(RunFailure(kind="analyzer", message="boom", target="Demo", analyzer="variables"),),
        )
    )

    code = run_cli(["runs", "show", record.run_id])

    assert code == 0
    text = capsys.readouterr().out
    assert "- [analyzer] Demo/variables: boom" in text
    assert ", skipped: not selected" in text
    assert " - variables exploded" in text


def test_findings_accepts_a_valid_analyzer_filter(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _record(run_id="20200101T000000000000Z-filter", findings=(_finding(),))
    _install_runs(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id, "--analyzer", "variables", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["filters"]["analyzer"] == ["variables"]
    assert len(payload["findings"]) == 1


def test_findings_group_by_analyzer_labels_known_and_unknown_keys(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    analyzers = (
        _analyzer(findings=(_finding(module_path=("Demo", "A")),)),
        _analyzer(
            key="custom-check",
            name="Custom check",
            findings=(_finding(module_path=("Demo", "B"), message="custom finding"),),
        ),
    )
    record = _record(run_id="20200101T000000000000Z-groups", analyzers=analyzers)
    _install_runs(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id, "--group-by", "analyzer"])

    assert code == 0
    text = capsys.readouterr().out
    assert "Variable issues (1)" in text
    assert "custom-check (1)" in text


def test_show_renders_location_explanation_and_suggestion(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    finding = _finding(
        file="/work/programs/Demo.s",
        line=5,
        column=3,
        end_line=7,
        site="EQ:One",
        explanation="the value is never read",
        suggestion="remove the declaration",
    )
    record = _record(run_id="20200101T000000000000Z-show", findings=(finding,))
    _install_runs(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id])

    assert code == 0
    text = capsys.readouterr().out
    assert "File:    /work/programs/Demo.s" in text
    assert "Line:    5-7" in text
    assert "Column:  3" in text
    assert "Site:    EQ:One" in text
    assert "Explanation: the value is never read" in text
    assert "Suggestion: remove the declaration" in text

    code = run_cli(["show", finding_id, "--run", record.run_id, "--format", "markdown"])

    assert code == 0
    markdown = capsys.readouterr().out
    assert "- **Location:**" in markdown
    assert "## Why it matters" in markdown
    assert "the value is never read" in markdown
    assert "## Suggested fix" in markdown


def test_analyze_text_without_completeness_omits_the_section() -> None:
    payload = cast(
        AnalyzePayload,
        {
            "run_id": "run-1",
            "summary": {"findings": 0, "occurrences": 0, "targets": 0, "analyzers": 0, "fail_on": "none"},
            "findings": [],
        },
    )

    lines = commands_module._analyze_text(payload)

    assert lines[0] == "Run: run-1"
    assert not any(line.startswith("Completeness:") for line in lines)


def test_runs_show_omits_the_analyzer_section_when_none_are_stored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = save_run(_record(run_id="20200101T000000000000Z-no-analyzers", analyzers=()))

    code = run_cli(["runs", "show", record.run_id])

    assert code == 0
    text = capsys.readouterr().out
    assert "Analyzers:" not in text.splitlines()
    assert "Run:       " + record.run_id in text


def test_analyze_many_target_failures_reports_the_omitted_count(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path, targets=[f"T{index}" for index in range(13)])
    result = ChecksRunResult(
        output_lines=("loader diagnostic",),
        targets=(),
        selected_analyzers=("variables",),
        failures=tuple(TargetLoadFailure(target_name=f"T{index}", message="root failed") for index in range(13)),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "text"])

    assert code == 2
    error = capsys.readouterr().err
    assert "and 1 more" in error
    assert "loader diagnostic" in error


def test_analyze_partial_text_lists_omitted_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path, targets=["Demo", *(f"T{index}" for index in range(13))])
    result = ChecksRunResult(
        output_lines=(),
        targets=_checks_result(_finding()).targets,
        selected_analyzers=("variables",),
        failures=tuple(TargetLoadFailure(target_name=f"T{index}", message="root failed") for index in range(13)),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "text", "--fail-on", "none"])

    assert code == 2
    text = capsys.readouterr().out
    assert "Failed targets (13):" in text
    assert "... and 1 more" in text


def test_findings_threshold_handles_warning_and_error_levels() -> None:
    info = flat_findings(_record(run_id="20200101T000000000000Z-info", findings=(_finding(severity="info"),)))
    warning = flat_findings(_record(run_id="20200102T000000000000Z-warning", findings=(_finding(severity="warning"),)))
    error = flat_findings(_record(run_id="20200103T000000000000Z-error", findings=(_finding(severity="error"),)))

    assert commands_module._findings_reach_threshold(info, "warning") is False
    assert commands_module._findings_reach_threshold(warning, "warning") is True
    assert commands_module._findings_reach_threshold(warning, "error") is False
    assert commands_module._findings_reach_threshold(error, "error") is True


def test_analyze_text_reports_completeness_without_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    result = ChecksRunResult(
        output_lines=(),
        targets=_checks_result(_finding()).targets,
        selected_analyzers=("variables",),
        completeness=(
            TargetCompleteness(
                target_name="Demo",
                suppressed_diagnostics={"unknown_directive": 1},
            ),
        ),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "text", "--fail-on", "none"])

    assert code == 0
    text = capsys.readouterr().out
    assert "Completeness: 1 of 1 target(s) analyzed." in text
    assert "Parser diagnostics accepted without a finding: unknown directive: 1" in text
    assert "A failed target was not analyzed" not in text
    assert "Reported from the analysis cache" not in text


def test_findings_text_notes_a_truncated_stored_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _record(
        run_id="20200101T000000000000Z-truncated",
        truncated=True,
        truncation_note="kept 2 of 8 lines",
        findings=(_finding(),),
    )
    _install_runs(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id])

    assert code == 0
    assert "Stored record truncated: kept 2 of 8 lines" in capsys.readouterr().out


def test_show_omits_optional_location_and_site_parts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    finding = _finding(file="/work/programs/Demo.s", line=5)
    record = _record(run_id="20200101T000000000000Z-plain", findings=(finding,))
    _install_runs(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id])

    assert code == 0
    text = capsys.readouterr().out
    assert "Line:    5" in text
    assert "Line:    5-" not in text
    assert "Site:" not in text

    code = run_cli(["show", finding_id, "--run", record.run_id, "--format", "markdown"])

    assert code == 0
    assert "- **Site:**" not in capsys.readouterr().out


def test_analyze_no_matching_analyzers_without_saving(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    result = ChecksRunResult(output_lines=(), targets=(), selected_analyzers=())
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--no-save", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_analyzers"
    assert payload["error"]["details"]["requested"] == ["variables"]
    assert list_runs() == ()


def test_analyze_total_target_failure_without_saving(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    result = ChecksRunResult(
        output_lines=("loader diagnostic",),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="root failed"),),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--no-save", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "target_load_failed"
    assert list_runs() == ()


def test_analyze_partial_failure_without_saving(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path, targets=["Demo", "Other"])
    result = ChecksRunResult(
        output_lines=(),
        targets=_checks_result(_finding()).targets,
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Other", message="root failed"),),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--no-save", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["failed_targets"] == 1
    assert list_runs() == ()


def test_analyze_preflight_failure_without_saving(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    result = ChecksRunResult(output_lines=(), targets=(), selected_analyzers=("variables",))
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--no-save", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "analysis_preflight_failed"
    assert payload["error"]["details"]["output"] == []
    assert list_runs() == ()


def test_analyze_analyzer_failure_with_a_stored_run_id_skips_the_second_save(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    result = ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="variables",
                        name="Variable issues",
                        status="failed",
                        summary="variables exploded",
                    ),
                ),
            ),
        ),
        selected_analyzers=("variables",),
        run_id="20200101T000000000000Z-stored",
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "analyzer_failed"
    assert list_runs() == ()


def test_analyze_text_reports_completeness_and_partial_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path, targets=["Demo", "Other"])
    result = ChecksRunResult(
        output_lines=(),
        targets=_checks_result(_finding()).targets,
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Other", message="root failed"),),
        completeness=(
            TargetCompleteness(
                target_name="Demo",
                suppressed_diagnostics={"unknown_directive": 2},
                unavailable_libraries=("Lib",),
                from_cache=True,
            ),
        ),
    )
    monkeypatch.setattr(commands_module, "collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "text", "--fail-on", "none"])

    assert code == 2
    text = capsys.readouterr().out
    assert "Failed targets (1):" in text
    assert "Completeness: 1 of 2 target(s) analyzed." in text
    assert "Library could not be loaded: Lib" in text
    assert "Parser diagnostics accepted without a finding: unknown directive: 2" in text
    assert "Reported from the analysis cache without recounting parser diagnostics: Demo" in text
    assert "A failed target was not analyzed" in text


def test_findings_latest_ignores_older_and_out_of_scope_unreadable_records(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    scope = str(project)
    record = _record(
        run_id="20200101T000000000000Z-ok",
        project_path=scope,
        findings=(_finding(),),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr(findings_module, "list_runs", lambda: (summary,))
    monkeypatch.setattr(findings_module, "load_run", lambda _run_id: record)
    scan = RunScan(
        summaries=(
            RunSummary(
                run_id="20990201T000000000000Z-other",
                started_at="2099-02-01T00:00:00Z",
                finished_at="2099-02-01T00:00:00Z",
                project_tag="Other",
                target_count=1,
                analyzer_count=1,
                issue_count=0,
                cancelled=False,
                project_path="/other/demo.slproj",
            ),
        ),
        skipped=(
            SkippedRun(run_id=record.run_id, reason="unreadable", project_path=scope),
            SkippedRun(
                run_id="20990101T000000000000Z-other",
                reason="unreadable",
                detail="bad record",
                project_path="/other/demo.slproj",
            ),
        ),
    )
    monkeypatch.setattr(commands_module, "scan_runs", lambda **_kwargs: scan)

    code = run_cli(["findings", "--project", str(project), "--run", "latest", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["run_id"] == record.run_id
    assert payload["summary"]["findings"] == 1


def test_a_failure_record_with_history_disabled_clears_the_run_id_file(tmp_path: Path) -> None:
    cfg = cast(
        ConfigDict,
        {
            "analyzed_programs_and_libraries": ["Demo"],
            "run_history": {"enabled": False, "limit": 50},
        },
    )
    run_id_file = tmp_path / "run-id"
    run_id_file.write_text("stale\n", encoding="utf-8")

    stored = commands_module._save_failure_record(
        cfg,
        project_path="/work/demo.slproj",
        status=commands_module.RUN_STATUS_FAILED,
        failures=(RunFailure(kind="target", message="could not load", target="Demo"),),
        message="failed",
        run_id_file=run_id_file,
    )

    assert stored is None
    assert run_id_file.read_text(encoding="utf-8") == ""
