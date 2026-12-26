"""Headless CLI command tests (project, analyzers, analyze, findings, show)."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

import pytest
from sattline_parser.models.ast_model import BasePicture

from sattlint import cache as cache_module
from sattlint.analyzers import registry as registry_module
from sattlint.analyzers.registry import AnalyzerMetadataDict, get_selectable_analyzers
from sattlint.application import checks as checks_module
from sattlint.application import checks_records
from sattlint.application.checks import (
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    TargetLoadFailure,
)
from sattlint.application.findings import AnalysisFinding
from sattlint.cli import _findings as findings_module
from sattlint.cli import _output as output_module
from sattlint.cli import commands as commands_module
from sattlint.cli import entry as entry_module
from sattlint.cli._findings import (
    FindingFilters,
    filter_findings,
    flat_findings,
    group_findings,
    resolve_run,
)
from sattlint.cli._output import CliError
from sattlint.cli._project import project_payload
from sattlint.cli.entry import build_cli_parser, run_cli
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase, parse_progress_line
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.io import load_project
from sattlint.runs import RunAnalyzerRecord, RunRecord, RunSummary, RunTargetRecord

# Captured before the shared fixture isolates the cache location per test.
_REAL_CACHE_DIR_LOCATION = cache_module.cache_dir_location

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_project(
    tmp_path: Path,
    *,
    target: str = "Demo",
    program_dir: str = "programs",
    targets: list[str] | None = None,
    analyzers: list[str] | None = None,
    capacities: dict[str, int] | None = None,
) -> Path:
    project = tmp_path / "demo.slproj"
    resolved_targets = [target] if targets is None else targets
    resolved_analyzers = ["variables"] if analyzers is None else analyzers
    resolved_capacities = capacities or {
        "identstring": 15,
        "tagstring": 30,
        "string": 40,
        "linestring": 80,
        "maxstring": 140,
    }
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(resolved_targets)}",
                f"analyzers = {json.dumps(resolved_analyzers)}",
                'mode = "official"',
                f'program_dir = "{program_dir}"',
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                *(f"{key} = {value}" for key, value in resolved_capacities.items()),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return project


def _run_record(*findings: AnalysisFinding) -> RunRecord:
    return RunRecord(
        run_id="run-1",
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
                        findings=tuple(findings),
                    ),
                ),
            ),
        ),
    )


def _finding(
    *,
    module_path: tuple[str, ...],
    kind: str = "unused",
    message: str = "declared but never read",
    site: str | None = None,
) -> AnalysisFinding:
    data = {"site": site} if site is not None else {}
    return AnalysisFinding(kind=kind, message=message, module_path=module_path, data=data)


def _fake_list_runs(*summaries: RunSummary) -> Callable[[], tuple[RunSummary, ...]]:
    def _list_runs() -> tuple[RunSummary, ...]:
        return summaries

    return _list_runs


def _fake_load_run(record: RunRecord | None) -> Callable[[str], RunRecord | None]:
    def _load_run(_run_id: str) -> RunRecord | None:
        return record

    return _load_run


def _fake_collect(result: ChecksRunResult) -> Callable[..., ChecksRunResult]:
    def _collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    return _collect


def _config(*, analyzed_programs_and_libraries: list[str] | None = None) -> ConfigDict:
    """A complete config table with the named loader knobs overridden."""
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    if analyzed_programs_and_libraries is not None:
        cfg["analyzed_programs_and_libraries"] = analyzed_programs_and_libraries
    return cfg


def _no_loaded_projects(_cfg: ConfigDict, **_kwargs: object) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
    return iter(())


def _target_is_not_library(*_args: object) -> bool:
    return False


def _self_check_ok(_cfg: Mapping[str, object]) -> bool:
    return True


def test_build_cli_parser_exposes_headless_commands() -> None:
    parser = build_cli_parser()
    args = parser.parse_args(["analyze", "--format", "json"])
    assert args.command == "analyze"
    assert args.format == "json"
    assert args.diagnostics == "full"
    assert args.run_id_file is None
    project_args = parser.parse_args(["project", "show", "--format", "json"])
    assert project_args.command == "project"
    assert project_args.project_command == "show"


def test_analyze_parser_accepts_diagnostics_and_run_id_file(tmp_path: Path) -> None:
    run_id_file = tmp_path / "run.id"
    args = build_cli_parser().parse_args(["analyze", "--diagnostics", "summary", "--run-id-file", str(run_id_file)])

    assert args.diagnostics == "summary"
    assert args.run_id_file == str(run_id_file)


def test_cli_version_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        build_cli_parser().parse_args(["--version"])
    assert exc_info.value.code == 0
    assert "sattlint" in capsys.readouterr().out


def test_usage_error_returns_two(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--bogus"])
    assert code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_usage_error_honors_json_format_in_any_position(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--bogus", "--format", "json"])
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "usage_error"

    code = run_cli(["analyze", "--format=json", "--bogus"])
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "usage_error"


def test_analyzers_list_json(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code = run_cli(["analyzers", "list", "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    entries = {entry["key"]: entry for entry in payload["analyzers"]}
    assert payload["schema_version"] == 2
    assert {"variables", "dataflow", "icf"} <= set(entries)
    assert all("cli_exposed" not in entry for entry in payload["analyzers"])
    assert all(isinstance(entry["slow"], bool) for entry in entries.values())
    assert entries["variables"]["slow"] is False
    assert entries["datatype-fields"]["slow"] is False
    assert entries["moduletype-usage"]["slow"] is False
    assert {key for key, entry in entries.items() if entry["slow"]} == set()


def test_project_show_resolves_paths(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    code = run_cli(["project", "show", "--project", str(project), "--format", "json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"]["path"] == str(project.resolve())
    assert payload["project"]["slproj_version"] == 2
    assert payload["project"]["targets"] == ["Demo"]
    assert payload["project"]["string_capacities"] == {
        "identstring": 15,
        "tagstring": 30,
        "string": 40,
        "linestring": 80,
        "maxstring": 140,
    }
    assert payload["project"]["paths"]["program_dir"] == str((tmp_path / "programs").resolve())


def test_project_show_reports_the_projects_own_capacity_values(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(
        tmp_path,
        capacities={"identstring": 10, "tagstring": 20, "string": 25, "linestring": 60, "maxstring": 100},
    )

    code = run_cli(["project", "show", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"]["string_capacities"] == {
        "identstring": 10,
        "tagstring": 20,
        "string": 25,
        "linestring": 60,
        "maxstring": 100,
    }


def test_project_validate_subcommand_is_gone(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code = run_cli(["project", "validate"])
    assert code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_findings_filters_and_groups(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = _run_record(
        _finding(module_path=("Demo", "A"), site="EQ:One"),
        _finding(module_path=("Demo", "A", "Sub"), site="EQ:Two"),
        _finding(module_path=("Demo", "B"), kind="shadowing"),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--module",
            "Demo.A",
            "--group-by",
            "module",
            "--format",
            "json",
        ],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["matched"] == 2
    assert payload["groups"] == [
        {"key": "Demo.A", "group_by": "module", "count": 1, "finding_ids": [payload["findings"][0]["id"]]},
        {
            "key": "Demo.A.Sub",
            "group_by": "module",
            "count": 1,
            "finding_ids": [payload["findings"][1]["id"]],
        },
    ]


def test_show_finding_by_stable_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = _run_record(_finding(module_path=("Demo", "A")))
    summary = RunSummary.from_record(record)
    finding_id = flat_findings(record)[0].id
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["show", finding_id, "--run", record.run_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["finding"]["id"] == finding_id
    assert payload["finding"]["module"] == "Demo.A"


def test_show_unknown_finding_returns_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = _run_record(_finding(module_path=("Demo", "A")))
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["show", "f_missing", "--run", record.run_id, "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "finding_not_found"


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


def test_analyze_json_output_and_fail_on(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(
        ["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == "run-analyze"
    assert payload["summary"]["findings"] == 1
    assert payload["findings"][0]["module"] == "Demo.A"

    code = run_cli(
        ["analyze", "--project", str(project), "--format", "json"],
    )
    assert code == 1


def test_analyze_uses_full_findings_when_the_stored_record_was_truncated(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(
        _finding(module_path=("Demo", "A")),
        _finding(module_path=("Demo", "B"), message="a different finding"),
    )
    truncated_record = replace(
        _run_record(),
        run_id="run-analyze",
        project_path=str(project.resolve()),
        selected_analyzers=("variables",),
        targets=(),
        truncated=True,
        truncation_note="Findings truncated: stored 0 of 2 findings.",
        reported_occurrence_count=2,
    )
    result = replace(result, stored_record=truncated_record)
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["findings"] == 2
    assert [finding["module"] for finding in payload["findings"]] == ["Demo.A", "Demo.B"]

    code = run_cli(["analyze", "--project", str(project), "--format", "ndjson"])
    assert code == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["module"] for line in lines if line["record_type"] == "finding"] == ["Demo.A", "Demo.B"]

    code = run_cli(["analyze", "--project", str(project), "--format", "text", "--fail-on", "warning"])
    assert code == 1
    assert "Findings: 2" in capsys.readouterr().out


def test_analyze_module_filter_can_hide_findings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(
        _finding(module_path=("Demo", "A")),
        _finding(module_path=("Demo", "B"), message="a different finding"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(
        ["analyze", "--project", str(project), "--module", "Demo.A", "--format", "json", "--fail-on", "none"],
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [finding["module"] for finding in payload["findings"]] == ["Demo.A"]
    assert payload["summary"]["total_findings"] == 2


def test_analyze_unknown_analyzer_returns_json_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)

    code = run_cli(
        ["analyze", "--project", str(project), "--analyzer", "not-real", "--format", "json"],
    )

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "unknown_analyzer"


def test_analyze_requires_an_analyzer_selection(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, analyzers=[])
    result = _checks_result(_finding(module_path=("Demo", "A")))
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_analyzers"
    message = payload["error"]["message"]
    assert "No analyzers selected" in message
    assert "variables" in message
    assert "sfc" in message
    assert "variables" in payload["error"]["details"]["available"]


def test_no_analyzer_selection_text_error_lists_the_keys_once(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, analyzers=[])
    monkeypatch.setattr(
        "sattlint.cli.commands.collect_checks_result",
        _fake_collect(_checks_result(_finding(module_path=("Demo", "A")))),
    )

    code = run_cli(["analyze", "--project", str(project), "--format", "text"])

    assert code == 2
    error = capsys.readouterr().err
    assert "No analyzers selected" in error
    assert "['" not in error
    assert error.count("alarm-integrity") == 1


def test_analyze_uses_the_project_analyzer_list(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, analyzers=["variables", "sfc"])
    result = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}

    def _collect(_cfg: object, keys: object, **_kwargs: object) -> ChecksRunResult:
        seen["keys"] = keys
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 0
    assert seen["keys"] == ["variables", "sfc"]
    capsys.readouterr()


def test_analyze_cli_analyzer_overrides_the_project_list(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, analyzers=["variables", "sfc"])
    result = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}

    def _collect(_cfg: object, keys: object, **_kwargs: object) -> ChecksRunResult:
        seen["keys"] = keys
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(
        ["analyze", "--project", str(project), "--analyzer", "dataflow", "--format", "json", "--fail-on", "none"]
    )

    assert code == 0
    assert seen["keys"] == ["dataflow"]
    capsys.readouterr()


def test_analyze_no_cache_keeps_the_parsed_graph(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """``--no-cache`` discards analyzer reports; it must not force a re-parse."""
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}

    def _collect(_cfg: object, _keys: object, **kwargs: object) -> ChecksRunResult:
        seen.update(kwargs)
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(["analyze", "--project", str(project), "--no-cache", "--format", "json", "--fail-on", "none"])

    assert code == 0
    assert seen["use_cache"] is False
    assert seen["refresh_ast"] is False
    capsys.readouterr()


def test_analyze_refresh_ast_rebuilds_the_parsed_graph(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}

    def _collect(_cfg: object, _keys: object, **kwargs: object) -> ChecksRunResult:
        seen.update(kwargs)
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(["analyze", "--project", str(project), "--refresh-ast", "--format", "json", "--fail-on", "none"])

    assert code == 0
    assert seen["refresh_ast"] is True
    assert seen["use_cache"] is True
    capsys.readouterr()


def test_parser_accepts_review_subcommand() -> None:
    args = build_cli_parser().parse_args(["review"])
    assert args.command == "review"
    assert args.target == []
    assert args.output_dir is None


def test_project_show_text_and_discovery(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    (tmp_path / ".slproj").write_text(project.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code = run_cli(["project", "show"])

    assert code == 0
    out = capsys.readouterr().out
    assert "Project:" in out
    assert "Version:   2" in out
    assert "Targets:   Demo" in out
    assert "Analyzers: variables" in out
    assert "String capacities:" in out
    for line in (
        "  identstring: 15",
        "  tagstring: 30",
        "  string: 40",
        "  linestring: 80",
        "  maxstring: 140",
    ):
        assert line in out
    assert "Analysis:" in out
    assert "source_byte_limit: 33554432" in out
    assert "Config:  " in out


def test_project_show_text_marks_a_missing_user_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)

    code = run_cli(["project", "show", "--project", str(project)])

    assert code == 0
    out = capsys.readouterr().out
    assert f"Config:  {tmp_path / 'config.toml'} (missing)" in out


def test_project_show_accepts_directory_and_reports_ambiguous(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    _write_project(tmp_path)

    code = run_cli(["project", "show", "--project", str(tmp_path), "--format", "json"])
    assert code == 0
    capsys.readouterr()

    second = tmp_path / "second.slproj"
    second.write_text((tmp_path / "demo.slproj").read_text(encoding="utf-8"), encoding="utf-8")
    code = run_cli(
        ["project", "show", "--project", str(tmp_path), "--format", "json"],
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_ambiguous"


def test_project_show_rejects_a_non_table_analysis(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    project.write_text(project.read_text(encoding="utf-8") + "analysis = 'nope'\n", encoding="utf-8")

    code = run_cli(["project", "show", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_invalid"
    assert "analysis" in payload["error"]["message"]


def test_project_show_reports_missing_project(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code = run_cli(
        ["project", "show", "--project", str(tmp_path / "absent.slproj"), "--format", "json"],
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "project_not_found"


def test_analyzers_list_text(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code = run_cli(["analyzers", "list"])
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("Analyzers (select with --analyzer KEY):\n")
    assert "Key" in out and "Category" in out and "Severity" in out and "Name" in out
    assert "  variables " in out
    assert "correctness" in out
    assert "warning" in out
    lines = out.splitlines()
    variables_line = next(line for line in lines if " variables " in line)
    datatype_line = next(line for line in lines if " datatype-fields " in line)
    assert variables_line.endswith("Variable issues")
    assert "(slow)" not in variables_line
    assert "(slow)" not in datatype_line


def test_analyzers_text_marks_plugin_slow_entries(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _Metadata:
        def to_dict(self) -> AnalyzerMetadataDict:
            return AnalyzerMetadataDict(
                key="custom-slow",
                name="Custom slow",
                description="Plugin analyzer with measured slow runtime.",
                category="correctness",
                severity="warning",
                slow=True,
            )

    class _Catalog:
        analyzers = (_Metadata(),)

    monkeypatch.setattr(registry_module, "get_default_analyzer_catalog", lambda: _Catalog())
    assert run_cli(["analyzers", "list"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1].endswith("Custom slow (slow)")


def test_analyze_parser_has_no_implicit_slow_filter_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(["analyze", "--exclude-slow"]) == 2
    assert "unrecognized arguments: --exclude-slow" in capsys.readouterr().err


def test_findings_exact_module_text_ndjson_and_output(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = _run_record(
        _finding(module_path=("Demo", "A")),
        _finding(module_path=("Demo", "A", "Sub")),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(
        ["findings", "--run", record.run_id, "--module", "Demo.A", "--exact-module"],
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Demo.A:" in out
    assert "Demo.A.Sub" not in out

    code = run_cli(["findings", "--run", record.run_id, "--format", "ndjson"])
    assert code == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["record_type"] == "envelope"
    assert lines[0]["run"]["run_id"] == record.run_id
    findings = [line for line in lines if line["record_type"] == "finding"]
    assert {line["module"] for line in findings} == {"Demo.A", "Demo.A.Sub"}

    output = tmp_path / "findings.json"
    code = run_cli(
        ["findings", "--run", record.run_id, "--limit", "1", "--format", "json", "--output", str(output)],
    )
    assert code == 0
    assert capsys.readouterr().out == ""
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["summary"]["matched"] == 2
    assert payload["summary"]["findings"] == 1


def test_findings_without_runs_returns_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs())
    code = run_cli(["findings", "--format", "json"])
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_runs"


def test_findings_latest_uses_the_project_context(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_project(tmp_path)
    record = RunRecord(
        run_id="run-1",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path=str(project.resolve()),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["findings", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["run_id"] == record.run_id
    assert payload["run"]["project_path"] == str(project.resolve())


def test_findings_latest_without_a_project_returns_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _run_record(_finding(module_path=("Demo", "A")))
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["findings", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "run_scope_unknown"


def test_show_text_and_markdown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    record = _run_record(
        _finding(
            module_path=("Demo", "A"),
            message="declared but never read",
            site="EQ:Control",
        )
    )
    summary = RunSummary.from_record(record)
    finding_id = flat_findings(record)[0].id
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["show", finding_id, "--run", record.run_id])
    assert code == 0
    out = capsys.readouterr().out
    assert "Site:" in out
    assert "Demo.A" in out

    code = run_cli(["show", finding_id, "--run", record.run_id, "--format", "markdown"])
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("# Unused variable: Demo.A")
    assert "**Finding:**" in out


def test_analyze_text_ndjson_and_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(
        ["analyze", "--project", str(project), "--format", "text", "--fail-on", "none"],
    )
    assert code == 0
    assert "Findings: 1" in capsys.readouterr().out

    code = run_cli(
        ["analyze", "--project", str(project), "--format", "ndjson", "--fail-on", "none"],
    )
    assert code == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["record_type"] == "envelope"
    assert [line["module"] for line in lines if line["record_type"] == "finding"] == ["Demo.A"]

    cancelled = ChecksRunResult(output_lines=(), targets=(), selected_analyzers=("variables",), cancelled=True)
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(cancelled))
    code = run_cli(["analyze", "--project", str(project)])
    assert code == 130


def test_analyze_summary_diagnostics_stream_live_without_repeating_the_transcript(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    base = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}

    def _collect(_cfg: object, _keys: object, **kwargs: object) -> ChecksRunResult:
        seen.update(kwargs)
        emit = kwargs.get("emit_output")
        assert callable(emit)
        emit("Target: Demo")
        return ChecksRunResult(
            output_lines=("Target: Demo",),
            targets=base.targets,
            selected_analyzers=base.selected_analyzers,
            run_id=base.run_id,
        )

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(
        ["analyze", "--project", str(project), "--diagnostics", "summary", "--fail-on", "none"],
    )

    assert code == 0
    assert seen["report_detail"] == "summary"
    assert callable(seen["emit_output"])
    # The live sink wrote the line once; the buffered transcript is not replayed.
    assert capsys.readouterr().err.count("Target: Demo") == 1


def test_analyze_full_diagnostics_keeps_the_buffered_transcript(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    base = _checks_result(_finding(module_path=("Demo", "A")))
    seen: dict[str, object] = {}
    result = ChecksRunResult(
        output_lines=("Target: Demo",),
        targets=base.targets,
        selected_analyzers=base.selected_analyzers,
        run_id=base.run_id,
    )

    def _collect(_cfg: object, _keys: object, **kwargs: object) -> ChecksRunResult:
        seen.update(kwargs)
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(["analyze", "--project", str(project), "--fail-on", "none"])

    assert code == 0
    assert seen["emit_output"] is None
    assert capsys.readouterr().err.count("Target: Demo") == 1


def test_analyze_summary_diagnostics_keeps_every_finding_in_text_output(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(
        _finding(module_path=("Demo", "A")),
        _finding(module_path=("Demo", "B"), message="a different finding"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--diagnostics",
            "summary",
            "--format",
            "text",
            "--fail-on",
            "none",
        ],
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "Findings: 2" in out
    assert "Demo.A:" in out
    assert "Demo.B:" in out


def test_internal_result_only_skips_building_and_writing_the_finding_document(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    def fail_flat_findings(_record: RunRecord) -> NoReturn:
        raise AssertionError("result-only output must not flatten findings")

    monkeypatch.setattr(commands_module, "flat_findings", fail_flat_findings)
    run_id_file = tmp_path / "run.id"
    output_file = tmp_path / "result.ndjson"

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            "ndjson",
            "--output",
            str(output_file),
            "--run-id-file",
            str(run_id_file),
            "--internal-result-only",
        ],
    )

    assert code == 0
    assert run_id_file.read_text(encoding="utf-8").strip() == "run-analyze"
    assert not output_file.exists()
    assert capsys.readouterr().out == ""


def test_internal_result_only_writes_only_the_partial_failure_envelope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=["Demo", "Other"])
    partial = replace(
        _checks_result(_finding(module_path=("Demo", "A"))),
        failures=(TargetLoadFailure(target_name="Bad", message="Bad could not be loaded", kind="load"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(partial))

    def fail_flat_findings(_record: RunRecord) -> NoReturn:
        raise AssertionError("result-only output must not flatten findings")

    monkeypatch.setattr(commands_module, "flat_findings", fail_flat_findings)
    output_file = tmp_path / "result.ndjson"

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            "ndjson",
            "--output",
            str(output_file),
            "--internal-result-only",
        ],
    )

    assert code == 2
    assert capsys.readouterr().out == ""
    envelope = json.loads(output_file.read_text(encoding="utf-8").splitlines()[0])
    assert envelope["record_type"] == "envelope"
    assert envelope["failures"][0]["target"] == "Bad"
    assert envelope["failed_targets"] == 1


def test_internal_result_only_writes_a_json_envelope_for_partial_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=["Demo", "Other"])
    partial = replace(
        _checks_result(_finding(module_path=("Demo", "A"))),
        failures=(TargetLoadFailure(target_name="Bad", message="Bad could not be loaded", kind="load"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(partial))
    output_file = tmp_path / "result.json"

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            "json",
            "--output",
            str(output_file),
            "--internal-result-only",
        ],
    )

    assert code == 2
    assert capsys.readouterr().out == ""
    envelope = json.loads(output_file.read_text(encoding="utf-8"))
    assert envelope["command"] == "analyze"
    assert envelope["failed_targets"] == 1
    assert envelope["failures"][0]["target"] == "Bad"


def test_analyze_writes_the_run_id_file_after_persistence(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))
    run_id_file = tmp_path / "run.id"

    code = run_cli(
        ["analyze", "--project", str(project), "--run-id-file", str(run_id_file), "--fail-on", "none"],
    )

    assert code == 0
    assert run_id_file.read_text(encoding="utf-8").strip() == "run-analyze"
    capsys.readouterr()


def test_blank_run_id_file_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--run-id-file", ""])

    assert code == 2
    assert "--run-id-file must not be empty." in capsys.readouterr().err


def test_analyze_preflight_and_no_analyzers_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    preflight = ChecksRunResult(
        output_lines=("self-check failed",),
        targets=(),
        selected_analyzers=("variables",),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(preflight))
    code = run_cli(
        ["analyze", "--project", str(project), "--format", "json"],
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "analysis_preflight_failed"

    no_analyzers = ChecksRunResult(output_lines=(), targets=(), selected_analyzers=())
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(no_analyzers))
    code = run_cli(
        ["analyze", "--project", str(project), "--format", "json"],
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_analyzers"


def test_analyze_module_filter_rejects_a_prefix_that_matches_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(
        _finding(module_path=("Demo", "A")),
        _finding(module_path=("Demo", "B"), message="a different finding"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(
        ["analyze", "--project", str(project), "--module", "Demo.A", "--format", "json", "--fail-on", "none"]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [finding["module"] for finding in payload["findings"]] == ["Demo.A"]
    # The module filter narrows the report, not the stored run.
    assert payload["summary"]["total_findings"] == 2

    code = run_cli(["analyze", "--project", str(project), "--module", "Nope", "--format", "json", "--fail-on", "none"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "unknown_module"
    assert "Nope" in error["error"]["message"]

    code = run_cli(["analyze", "--project", str(project), "--module", " ", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "usage_error"


def test_analyze_module_filter_accepts_the_target_name_as_its_root(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(
        _finding(module_path=("BasePicture", "Pump"), site="FP:One"),
        _finding(module_path=("BasePicture", "Valve"), message="a different finding", site="FP:Two"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    def analyzed(module: str) -> tuple[int, list[str]]:
        code = run_cli(
            ["analyze", "--project", str(project), "--module", module, "--format", "json", "--fail-on", "none"]
        )
        if code != 0:
            return code, []
        payload = json.loads(capsys.readouterr().out)
        return code, [finding["module"] for finding in payload["findings"]]

    # A configured target name selects every finding that target reported.
    assert analyzed("Demo") == (0, ["BasePicture.Pump", "BasePicture.Valve"])
    # A target name plus a module path selects below that path in the target.
    assert analyzed("Demo.Pump") == (0, ["BasePicture.Pump"])
    # The raw picture-rooted path keeps working.
    assert analyzed("BasePicture.Valve") == (0, ["BasePicture.Valve"])

    code = run_cli(["analyze", "--project", str(project), "--module", "Other", "--format", "json", "--fail-on", "none"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)
    assert error["error"]["code"] == "unknown_module"


def test_finding_filters_scope_a_module_path_to_its_target() -> None:
    record = _run_record(_finding(module_path=("BasePicture", "Pump", "Sub")))
    findings = flat_findings(record)

    def modules(filters: FindingFilters) -> list[str]:
        return [finding.module for finding in filter_findings(findings, filters)]

    assert modules(FindingFilters(modules=("demo.pump",))) == ["BasePicture.Pump.Sub"]
    assert modules(FindingFilters(modules=("Demo.Pump",), exact_module=True)) == []
    assert modules(FindingFilters(modules=("Demo.BasePicture.Pump.Sub",), exact_module=True)) == [
        "BasePicture.Pump.Sub"
    ]
    assert modules(FindingFilters(modules=("Other.Pump",))) == []


def test_analyze_target_load_failure_is_not_reported_as_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = _checks_result(_finding(module_path=("Demo", "A")))
    failed = ChecksRunResult(
        output_lines=("loader diagnostic",),
        targets=result.targets,
        selected_analyzers=result.selected_analyzers,
        failures=(TargetLoadFailure(target_name="Broken", message="root failed"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(failed))

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "target_load_failed"
    assert payload["error"]["details"]["Broken"] == "root failed"
    assert any("program_dir is relative" in warning for warning in payload["error"]["details"].get("warnings", ()))


def test_analyze_json_failure_stderr_stays_machine_readable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    base = _checks_result(_finding(module_path=("Demo", "A")))
    failed = ChecksRunResult(
        output_lines=("loader diagnostic",),
        targets=base.targets,
        selected_analyzers=base.selected_analyzers,
        failures=(TargetLoadFailure(target_name="Broken", message="root failed"),),
    )

    def collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        logging.getLogger("SattLint").error("loader traceback detail")
        return failed

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", collect)

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "target_load_failed"


def test_analyze_unknown_target_returns_json_error(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    code = run_cli(
        ["analyze", "--project", str(project), "--target", "Nope", "--format", "json"],
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "unknown_target"


def test_run_cli_internal_error_is_masked(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _explode(_args: argparse.Namespace) -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(commands_module, "command_analyzers_list", _explode)

    code = run_cli(["analyzers", "list", "--format", "json"])
    assert code == 3
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "internal_error"
    assert "boom" in payload["error"]["message"]


def test_findings_differing_only_in_data_payload_stay_separate() -> None:
    first = AnalysisFinding(
        kind="read_before_write",
        message="read before write",
        module_path=("Demo", "A"),
        data={"site": "IF Start THEN", "previous": "IF First THEN"},
    )
    second = AnalysisFinding(
        kind="read_before_write",
        message="read before write",
        module_path=("Demo", "A"),
        data={"site": "IF Start THEN", "previous": "IF Second THEN"},
    )

    findings = flat_findings(_run_record(first, second))

    assert len(findings) == 2
    previous = [finding.finding.data["previous"] for finding in findings]
    assert "IF First THEN" in previous
    assert "IF Second THEN" in previous


def test_finding_filters_and_all_groupings() -> None:
    record = _run_record(
        _finding(module_path=("BasePicture", "Demo", "A"), kind="unused"),
        _finding(module_path=("BasePicture", "Demo", "B"), kind="shadowing"),
        _finding(module_path=("BasePicture", "Other", "A"), kind="unused"),
    )
    findings = flat_findings(record)

    selected = filter_findings(
        findings,
        FindingFilters(
            targets=("Demo",),
            analyzers=("variables",),
            modules=("BasePicture.Demo",),
            kinds=("unused",),
        ),
    )
    assert [finding.module for finding in selected] == ["BasePicture.Demo.A"]

    by_kind = filter_findings(findings, FindingFilters(kinds=("unused",)))
    assert [finding.module for finding in by_kind] == ["BasePicture.Demo.A", "BasePicture.Other.A"]
    by_mixed_kinds = filter_findings(findings, FindingFilters(kinds=("unused", "shadowing")))
    assert [finding.module for finding in by_mixed_kinds] == [
        "BasePicture.Demo.A",
        "BasePicture.Demo.B",
        "BasePicture.Other.A",
    ]

    assert group_findings(findings, "none") == []
    assert {group["key"] for group in group_findings(findings, "analyzer")} == {"variables"}
    assert {group["key"] for group in group_findings(findings, "kind")} == {"unused", "shadowing"}


def test_finding_filters_match_names_by_language_identity() -> None:
    record = _run_record(
        _finding(module_path=("Straße", "A")),
        _finding(module_path=("STRASSE", "A")),
    )
    findings = flat_findings(record)

    def filtered(modules: tuple[str, ...]) -> list[str]:
        return [finding.module_path[0] for finding in filter_findings(findings, FindingFilters(modules=modules))]

    assert filtered(("straße",)) == ["Straße"]
    assert filtered(("strasse",)) == ["STRASSE"]
    assert [finding.target for finding in filter_findings(findings, FindingFilters(targets=("demo",)))] == [
        "Demo",
        "Demo",
    ]


def test_resolve_run_supports_prefix_and_rejects_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = _run_record(_finding(module_path=("Demo", "A")))
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr(
        "sattlint.cli._findings.load_run", _fake_load_run(record if record.run_id.startswith("run-") else None)
    )

    assert resolve_run("run").run_id == "run-1"
    with pytest.raises(CliError) as exc_info:
        resolve_run("missing")
    assert exc_info.value.code == "run_not_found"


def test_collect_run_checks_result_records_saved_run_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    spec = get_selectable_analyzers()[0]
    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: tmp_path / "runs")
    result = checks_module.collect_run_checks_result(
        _config(analyzed_programs_and_libraries=["Demo"]),
        [spec.key],
        use_cache=False,
        persist_run=True,
        iter_loaded_projects_fn=_no_loaded_projects,
        get_enabled_analyzers_fn=lambda: [spec],
        target_is_library_fn=_target_is_not_library,
        self_check_fn=_self_check_ok,
    )

    assert result.run_id is not None
    assert (tmp_path / "runs" / f"{result.run_id}.json").exists()


def test_analyze_reports_analyzer_failures_with_exit_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    failed_target = ChecksTargetResult(
        target_name="Demo",
        is_library=False,
        analyzers=(
            ChecksAnalyzerResult(
                key="variables",
                name="Variable issues",
                status="failed",
                summary="Variable issues failed: boom",
            ),
        ),
    )
    failed_per_run = ChecksTargetResult(
        target_name="ICF configuration",
        is_library=False,
        analyzers=(
            ChecksAnalyzerResult(
                key="icf",
                name="ICF configuration",
                status="failed",
                summary="ICF configuration failed: boom",
            ),
        ),
        is_pseudo=True,
    )
    result = ChecksRunResult(
        output_lines=("Analyzing Demo: Variable issues (variables)",),
        targets=(failed_target, failed_per_run),
        selected_analyzers=("variables", "icf"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "analyzer_failed"
    details = payload["error"]["details"]
    assert details["Variable issues"] == "Variable issues failed: boom"
    assert details["ICF configuration"] == "ICF configuration failed: boom"


def test_analyze_analyzer_failure_text_mode_writes_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    result = ChecksRunResult(
        output_lines=("Analyzing Demo: Variable issues (variables)", "Variable issues failed: boom"),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="variables",
                        name="Variable issues",
                        status="failed",
                        summary="Variable issues failed: boom",
                    ),
                ),
            ),
        ),
        selected_analyzers=("variables",),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--fail-on", "none"])

    assert code == 2
    err = capsys.readouterr().err
    assert "Variable issues failed: boom" in err
    assert "1 analyzer(s) failed: Variable issues" in err


def test_analyze_without_configured_targets_fails_preflight_without_running(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=[])

    def _fail_start(*_args: object, **_kwargs: object) -> ChecksRunResult:
        pytest.fail("analysis must not start without targets")

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fail_start)

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_targets"
    assert payload["error"]["message"] == "No analysis targets are configured."


def test_analyze_runs_a_per_run_only_selection_without_targets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=[], analyzers=["icf"])
    calls: list[object] = []
    result = ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="ICF configuration",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="icf",
                        name="ICF configuration",
                        status="completed",
                        summary="ICF configuration: ok",
                    ),
                ),
                is_pseudo=True,
            ),
        ),
        selected_analyzers=("icf",),
        run_id="run-analyze",
    )

    def _collect(*args: object, **_kwargs: object) -> ChecksRunResult:
        calls.append(args)
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _collect)

    code = run_cli(["analyze", "--project", str(project), "--analyzer", "icf", "--format", "json", "--fail-on", "none"])

    assert code == 0
    assert calls
    payload = json.loads(capsys.readouterr().out)
    assert payload["selected_analyzers"] == ["icf"]


def test_analyze_a_per_target_selection_still_requires_targets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=[], analyzers=["icf"])

    def _fail_start(*_args: object, **_kwargs: object) -> ChecksRunResult:
        pytest.fail("a per-target selection must not start without targets")

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fail_start)

    code = run_cli(["analyze", "--project", str(project), "--analyzer", "variables", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "no_targets"


def test_analyze_self_check_failure_names_the_preflight(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    preflight = ChecksRunResult(
        output_lines=("❌ Self-check failed. Analysis aborted before the checks pipeline started.",),
        targets=(),
        selected_analyzers=("variables",),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(preflight))

    code = run_cli(["analyze", "--project", str(project), "--format", "text"])

    assert code == 2
    err = capsys.readouterr().err
    assert "Self-check failed" in err
    assert "Analysis aborted before the checks pipeline started" in err
    assert "['" not in err


def test_analyze_summary_counts_only_loaded_targets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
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
                        status="completed",
                        findings=(),
                    ),
                ),
            ),
            ChecksTargetResult(
                target_name="ICF configuration",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key="icf",
                        name="ICF configuration",
                        status="completed",
                        findings=(),
                    ),
                ),
                is_pseudo=True,
            ),
        ),
        selected_analyzers=("variables", "icf"),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["targets"] == 1


def test_emit_text_survives_a_non_utf8_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    class _AsciiStream:
        encoding = "ascii"

        def __init__(self) -> None:
            self.buffer = io.BytesIO()

        def write(self, text: str) -> int:
            raise UnicodeEncodeError("ascii", text, 0, len(text), "ordinal not in range(128)")

        def flush(self) -> None:
            return None

    stream = _AsciiStream()
    monkeypatch.setattr(sys, "stdout", stream)

    output_module.emit_text(["café"])

    assert stream.buffer.getvalue().decode("utf-8") == "café\n"


def test_emit_text_preserves_a_two_line_report_block(capsys: pytest.CaptureFixture[str]) -> None:
    output_module.emit_text(["Report: Variable issues\nTarget: Demo\nStatus: issues"])

    out = capsys.readouterr().out

    assert out == "Report: Variable issues\nTarget: Demo\nStatus: issues\n"
    assert "?" not in out


def test_emit_text_neutralizes_ansi_in_a_message(capsys: pytest.CaptureFixture[str]) -> None:
    output_module.emit_text(["declared but never read \x1b[31mred\x1b[0m"])

    out = capsys.readouterr().out

    assert out == "declared but never read ?[31mred?[0m\n"
    assert "\x1b" not in out


def test_analyze_diagnostics_keep_report_line_structure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    base = _checks_result(_finding(module_path=("Demo", "A")))
    result = ChecksRunResult(
        output_lines=(
            "\n--- Running checks ---",
            "Report: Variable issues\nTarget: Demo\nStatus: issues",
        ),
        targets=base.targets,
        selected_analyzers=base.selected_analyzers,
        run_id=base.run_id,
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(result))

    code = run_cli(["analyze", "--project", str(project), "--fail-on", "none"])

    assert code == 0
    err = capsys.readouterr().err
    assert "--- Running checks ---\nReport: Variable issues\nTarget: Demo\nStatus: issues\n" in err
    assert "?Target:" not in err


def test_findings_text_keeps_a_target_name_newline_on_one_line(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    verbatim = AnalysisFinding(kind="unused", message="declared but never read", module_path=("Demo", "A"))
    record = RunRecord(
        run_id="newline-target",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        selected_analyzers=("variables",),
        targets=(
            RunTargetRecord(
                target_name="Demo\nInjected",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(verbatim,),
                    ),
                ),
            ),
        ),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["findings", "--run", record.run_id])

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert "Demo?Injected" in lines[1]


def test_emit_ndjson_streams_each_record_before_the_next_is_produced(monkeypatch: pytest.MonkeyPatch) -> None:
    writes: list[str] = []

    class _Stream:
        def write(self, text: str) -> int:
            writes.append(text)
            return len(text)

        def flush(self) -> None:
            return None

    def records() -> Iterator[dict[str, object]]:
        yield {"record": 1}
        assert writes == ['{"record":1}\n']
        yield {"record": 2}

    monkeypatch.setattr(sys, "stdout", _Stream())

    output_module.emit_ndjson(records())

    assert writes == ['{"record":1}\n', '{"record":2}\n']


def test_emit_text_publishes_a_complete_document(tmp_path: Path) -> None:
    target = tmp_path / "report.txt"
    target.write_text("previous", encoding="utf-8")

    output_module.emit_text(["first", "second"], output=target)

    assert target.read_text(encoding="utf-8") == "first\nsecond\n"
    assert list(tmp_path.glob("*.tmp")) == []


def test_emit_json_publishes_a_complete_document(tmp_path: Path) -> None:
    target = tmp_path / "report.json"

    output_module.emit_json({"command": "analyze", "findings": [1, 2]}, output=target)

    assert json.loads(target.read_text(encoding="utf-8")) == {"command": "analyze", "findings": [1, 2]}
    assert list(tmp_path.glob("*.tmp")) == []


def test_text_output_failure_leaves_the_previous_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "report.txt"
    target.write_text("previous", encoding="utf-8")

    def _fail_mid_write(temp_path: Path, text: str) -> None:
        temp_path.write_text(text[:3], encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(output_module, "_write_temp_text", _fail_mid_write)

    with pytest.raises(CliError) as error:
        output_module.emit_text(["replacement"], output=target)

    assert error.value.code == "output_write_failed"
    assert target.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.glob("*.tmp")) == []


def test_json_output_failure_leaves_no_partial_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "report.json"

    def _fail_replace(_source: Path, _target: Path) -> None:
        raise OSError("cross-device link")

    monkeypatch.setattr(output_module.os, "replace", _fail_replace)

    with pytest.raises(CliError) as error:
        output_module.emit_json({"command": "analyze"}, output=target)

    assert error.value.code == "output_write_failed"
    assert not target.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_ndjson_output_failure_leaves_the_previous_document(tmp_path: Path) -> None:
    target = tmp_path / "findings.ndjson"
    target.write_text('{"stale":true}\n', encoding="utf-8")

    def records() -> Iterator[dict[str, object]]:
        yield {"record": 1}
        raise OSError("disk full")

    with pytest.raises(CliError) as error:
        output_module.emit_ndjson(records(), output=target)

    assert error.value.code == "output_write_failed"
    assert target.read_text(encoding="utf-8") == '{"stale":true}\n'
    assert list(tmp_path.glob("*.tmp")) == []


def test_ndjson_output_publishes_every_record(tmp_path: Path) -> None:
    target = tmp_path / "findings.ndjson"

    output_module.emit_ndjson([{"record": 1}, {"record": 2}], output=target)

    assert target.read_text(encoding="utf-8") == '{"record":1}\n{"record":2}\n'
    assert list(tmp_path.glob("*.tmp")) == []


def test_emit_text_keeps_the_mode_of_an_existing_target(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not meaningful on Windows")
    target = tmp_path / "report.txt"
    target.write_text("previous", encoding="utf-8")
    target.chmod(0o600)

    output_module.emit_text(["replacement"], output=target)

    assert target.read_text(encoding="utf-8") == "replacement\n"
    assert target.stat().st_mode & 0o777 == 0o600


def test_ndjson_output_cleans_up_after_a_generator_error(tmp_path: Path) -> None:
    target = tmp_path / "findings.ndjson"
    target.write_text('{"stale":true}\n', encoding="utf-8")

    def records() -> Iterator[dict[str, object]]:
        yield {"record": 1}
        raise RuntimeError("iterator failed")

    with pytest.raises(RuntimeError, match="iterator failed"):
        output_module.emit_ndjson(records(), output=target)

    assert target.read_text(encoding="utf-8") == '{"stale":true}\n'
    assert list(tmp_path.glob("*.tmp")) == []


def test_json_error_envelope_uses_the_document_formatting(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--format", "json", "--bogus"])

    assert code == 2
    err = capsys.readouterr().err
    assert err == json.dumps(json.loads(err), indent=2, ensure_ascii=False) + "\n"


def test_project_payload_reports_paths_without_creating_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        # Windows keeps both the cache and the user config under %APPDATA%.
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(blocked))
        expected_cache = blocked / "sattlint" / "cache"
        expected_review = blocked / "sattlint" / "change-review"
    else:
        blocked_cache = tmp_path / "blocked-cache"
        blocked_cache.write_text("not a directory", encoding="utf-8")
        blocked_config = tmp_path / "blocked-config"
        blocked_config.write_text("not a directory", encoding="utf-8")
        monkeypatch.setenv("XDG_CACHE_HOME", str(blocked_cache))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(blocked_config))
        expected_cache = blocked_cache / "sattlint"
        expected_review = blocked_config / "sattlint" / "change-review"
    monkeypatch.setattr(cache_module, "cache_dir_location", _REAL_CACHE_DIR_LOCATION)

    project = load_project(_write_project(tmp_path))
    payload = project_payload(project)

    assert Path(payload["cache_dir"]) == expected_cache
    assert Path(payload["runs_dir"]) == expected_cache / "runs"
    assert Path(payload["review_output_dir"]) == expected_review
    assert payload["config"]["exists"] is False
    assert payload["string_capacities"]["string"] == 40


def test_analyze_all_targets_failed_is_a_load_failure_not_a_preflight_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    failed = ChecksRunResult(
        output_lines=("loader diagnostic",),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="root failed"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(failed))

    code = run_cli(["analyze", "--project", str(project), "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "target_load_failed"


def test_resolve_run_latest_falls_back_to_a_readable_record(monkeypatch: pytest.MonkeyPatch) -> None:
    summaries = [
        RunSummary.from_record(RunRecord(run_id=run_id, started_at="s", finished_at="f", project_tag="p"))
        for run_id in ("newest", "older")
    ]
    monkeypatch.setattr(findings_module, "list_runs", lambda: tuple(summaries))

    def _load(run_id: str) -> RunRecord | None:
        if run_id == "newest":
            return None
        return RunRecord(run_id=run_id, started_at="s", finished_at="f", project_tag="p")

    monkeypatch.setattr(findings_module, "load_run", _load)

    record = resolve_run("latest")

    assert record.run_id == "older"


def test_resolve_run_reports_ambiguous_prefix_and_rejects_an_empty_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        RunSummary.from_record(RunRecord(run_id=run_id, started_at="s", finished_at="f", project_tag="p"))
        for run_id in ("abc1", "abc2")
    ]
    monkeypatch.setattr(findings_module, "list_runs", lambda: tuple(summaries))

    with pytest.raises(CliError) as ambiguous:
        resolve_run("abc")
    assert ambiguous.value.code == "run_ambiguous"

    with pytest.raises(CliError) as empty:
        resolve_run("   ")
    assert empty.value.code == "run_invalid"


def test_resolve_run_latest_prefers_the_current_project(monkeypatch: pytest.MonkeyPatch) -> None:
    summaries = [
        RunSummary.from_record(
            RunRecord(run_id="other", started_at="s", finished_at="f", project_tag="p", project_path="/p/other.slproj")
        ),
        RunSummary.from_record(
            RunRecord(run_id="mine", started_at="s", finished_at="f", project_tag="p", project_path="/p/mine.slproj")
        ),
    ]
    monkeypatch.setattr(findings_module, "list_runs", lambda: tuple(summaries))

    def _load(run_id: str) -> RunRecord:
        return RunRecord(
            run_id=run_id, started_at="s", finished_at="f", project_tag="p", project_path=f"/p/{run_id}.slproj"
        )

    monkeypatch.setattr(findings_module, "load_run", _load)

    assert resolve_run("latest", project_path="/p/mine.slproj").run_id == "mine"
    assert resolve_run("latest").run_id == "other"


def test_resolve_run_latest_rejects_a_project_with_no_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    summaries = [
        RunSummary.from_record(
            RunRecord(run_id="other", started_at="s", finished_at="f", project_tag="p", project_path="/p/other.slproj")
        )
    ]
    monkeypatch.setattr(findings_module, "list_runs", lambda: tuple(summaries))

    with pytest.raises(CliError) as error:
        resolve_run("latest", project_path="/p/mine.slproj")

    assert error.value.code == "no_runs_for_project"


def test_analyze_output_write_failure_is_a_user_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    monkeypatch.setattr(
        "sattlint.cli.commands.collect_checks_result",
        _fake_collect(_checks_result(_finding(module_path=("Demo", "A")))),
    )
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")

    code = run_cli(
        ["analyze", "--project", str(project), "--format", "json", "--output", str(blocked / "out.json")],
    )

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "output_write_failed"


def test_analyze_failure_removes_a_stale_output_artifact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    artifact = tmp_path / "findings.json"
    artifact.write_text('{"stale": true}', encoding="utf-8")
    failed = ChecksRunResult(
        output_lines=(),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="boom"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(failed))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--output", str(artifact)])

    assert code == 2
    assert not artifact.exists()


def test_analyze_failure_leaves_a_non_artifact_output_path_intact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    source = tmp_path / "Demo.x"
    source.write_text("MODULE Demo\nEND_MODULE\n", encoding="utf-8")
    failed = ChecksRunResult(
        output_lines=(),
        targets=(),
        selected_analyzers=("variables",),
        failures=(TargetLoadFailure(target_name="Demo", message="boom"),),
    )
    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect(failed))

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--output", str(source)])

    assert code == 2
    assert source.read_text(encoding="utf-8") == "MODULE Demo\nEND_MODULE\n"


def test_findings_grouped_text_uses_human_labels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _run_record(_finding(module_path=("Demo", "A"), kind="unused"))
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", _fake_list_runs(summary))
    monkeypatch.setattr("sattlint.cli._findings.load_run", _fake_load_run(record))

    code = run_cli(["findings", "--run", record.run_id, "--group-by", "kind"])

    assert code == 0
    out = capsys.readouterr().out
    assert "Unused variable (1)" in out
    assert "unused (1)" not in out


def test_closed_pipe_exits_141(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Sink:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def _broken(_args: argparse.Namespace) -> int:
        raise BrokenPipeError

    sink = _Sink()
    monkeypatch.setattr(sys, "stdout", sink)
    monkeypatch.setattr(entry_module, "_dispatch_analyzers", _broken)

    assert run_cli(["analyzers", "list"]) == 141
    assert sink.closed is True


def test_project_show_quiet_suppresses_config_warnings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.toml").write_text('program_dirr = "typo"\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_dir))

    code = run_cli(["project", "show", "--project", str(project), "--quiet"])

    assert code == 0
    assert "Config warning" not in capsys.readouterr().err


def test_project_analyzer_findings_survive_without_a_phantom_target() -> None:
    record = RunRecord(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="Demo",
        project_analyzers=(
            RunAnalyzerRecord(
                key="icf",
                name="ICF configuration",
                status="completed",
                findings=(AnalysisFinding(kind="icf_drift", message="drift", module_path=("Demo",)),),
            ),
        ),
    )

    flat = flat_findings(record)

    assert [finding.analyzer_key for finding in flat] == ["icf"]
    assert [finding.target for finding in flat] == [""]
    assert record.targets == ()
    assert record.issue_count == 1


def test_findings_rejects_a_blank_module_filter(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["findings", "--module", ""])

    assert code == 2
    assert "--module must not be empty." in capsys.readouterr().err


def test_analyze_rejects_a_blank_filter_value(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--target", "  "])

    assert code == 2
    assert "--target must not be empty." in capsys.readouterr().err


def test_findings_rejects_a_negative_limit(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["findings", "--limit", "-3"])

    assert code == 2
    assert "must be zero or greater" in capsys.readouterr().err


def test_exact_module_requires_a_module_filter(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["findings", "--exact-module"])

    assert code == 2
    assert "--exact-module requires --module." in capsys.readouterr().err


def test_blank_project_value_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["project", "show", "--project", ""])

    assert code == 2
    assert "--project must not be empty." in capsys.readouterr().err


def test_blank_output_value_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--output", ""])

    assert code == 2
    assert "--output must not be empty." in capsys.readouterr().err


def test_repeated_format_flag_uses_the_last_value(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyzers", "list", "--format", "json", "--format", "text"])

    assert code == 0
    out = capsys.readouterr().out
    assert not out.lstrip().startswith("{")
    assert "Variable issues" in out


def test_usage_error_fallback_uses_the_last_format_flag(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_cli(["analyze", "--format", "json", "--format", "text", "--bogus"])

    assert code == 2
    assert capsys.readouterr().err.startswith("sattlint: ")


def test_analyze_progress_flag_is_parsed() -> None:
    args = build_cli_parser().parse_args(["analyze", "--progress", "--analyzer", "variables"])

    assert args.progress is True


def test_analyze_progress_writer_emits_a_parseable_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    writer = commands_module.stderr_progress_writer()
    writer(
        AnalysisProgressEvent(
            phase=ProgressPhase.LOADING,
            target_total=2,
            target_index=1,
            target_name="Demo",
        )
    )

    captured = capsys.readouterr()
    event = parse_progress_line(captured.err.strip())

    assert captured.out == ""
    assert event is not None
    assert (event.phase, event.target_index, event.target_total, event.target_name) == (
        ProgressPhase.LOADING,
        1,
        2,
        "Demo",
    )
