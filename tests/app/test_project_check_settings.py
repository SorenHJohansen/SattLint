"""`project check` validates analyzer settings, not only files and targets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.cli.entry import run_cli


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_project(root: Path, *, analysis: str = "") -> Path:
    programs = root / "programs"
    programs.mkdir(parents=True, exist_ok=True)
    (programs / "Demo.x").write_text("(* module *)\n", encoding="utf-8")
    project = root / ".slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                'analyzed_programs_and_libraries = ["Demo"]',
                'analyzers = ["variables"]',
                'mode = "official"',
                f"program_dir = {json.dumps(programs.as_posix())}",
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
                "[analysis]",
                analysis,
                "",
            ]
        ),
        encoding="utf-8",
    )
    return project


def test_project_check_reports_an_invalid_analyzer_setting_with_exit_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path, analysis='module_grid = "x"')

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert any("analysis.module_grid" in error for error in payload["errors"])


def test_project_check_reports_a_value_error_in_text_with_exit_2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path, analysis='module_grid = "x"')

    code = run_cli(["project", "check", "--format", "text"])

    assert code == 2
    out = capsys.readouterr().out
    assert "Result:  failed" in out
    assert "analysis.module_grid" in out


def test_project_check_still_exits_0_for_a_valid_analyzer_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path, analysis="module_grid = 0.05")

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
