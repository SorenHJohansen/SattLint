"""`project migrate` upgrades a version 1 project and reports what it changed."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sattlint.cli._output import CliError
from sattlint.cli.commands import command_project_migrate
from sattlint.cli.entry import run_cli
from sattlint.project.io import SLPROJ_FILENAME, SLPROJ_VERSION, init_project, load_project

VERSION_ONE = "\n".join(
    [
        "slproj_version = 1",
        'analyzed_programs_and_libraries = ["Demo"]',
        'analyzers = ["variables"]',
        'mode = "official"',
        'program_dir = "."',
        'ABB_lib_dir = ""',
        'icf_dir = ""',
        "other_lib_dirs = []",
        "",
    ]
)


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _args(project: Path, *, output_format: str = "json") -> argparse.Namespace:
    return argparse.Namespace(project=str(project), format=output_format, output=None, quiet=False)


def _write_version_one(path: Path) -> None:
    path.write_text(VERSION_ONE, encoding="utf-8")


def test_migrate_runs_through_the_cli_and_writes_the_backup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / SLPROJ_FILENAME
    _write_version_one(project)

    code = run_cli(["project", "migrate", "--project", str(project), "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "project migrate"
    assert payload["changed"] is True
    assert payload["from_version"] == 1
    assert payload["to_version"] == SLPROJ_VERSION
    assert Path(payload["backup"]).is_file()
    assert load_project(project).data["slproj_version"] == SLPROJ_VERSION


def test_migrate_upgrades_a_version_one_file_and_reports_the_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / SLPROJ_FILENAME
    _write_version_one(project)

    code = command_project_migrate(_args(project))

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "project migrate"
    assert payload["changed"] is True
    assert payload["from_version"] == 1
    assert payload["to_version"] == SLPROJ_VERSION
    assert payload["backup"] == str(tmp_path / f"{SLPROJ_FILENAME}.v1.bak")
    assert Path(payload["backup"]).is_file()
    assert load_project(project).data["slproj_version"] == SLPROJ_VERSION


def test_migrate_text_reports_the_version_and_backup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / SLPROJ_FILENAME
    _write_version_one(project)

    code = command_project_migrate(_args(project, output_format="text"))

    assert code == 0
    output = capsys.readouterr().out
    assert "Migrated project:" in output
    assert "Version: 1 -> 2" in output
    assert f"{SLPROJ_FILENAME}.v1.bak" in output


def test_migrate_leaves_a_version_two_file_untouched(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / SLPROJ_FILENAME
    init_project(project)
    before = project.read_bytes()

    code = command_project_migrate(_args(project))

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["changed"] is False
    assert payload["backup"] is None
    assert project.read_bytes() == before


def test_migrate_refuses_a_broken_version_one_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = tmp_path / SLPROJ_FILENAME
    project.write_text(f"{VERSION_ONE}[string_capacities]\nidentstring = 0\n", encoding="utf-8")

    with pytest.raises(CliError) as excinfo:
        command_project_migrate(_args(project))

    assert excinfo.value.code == "project_invalid"
    assert "positive integer" in excinfo.value.message
    capsys.readouterr()
    assert "slproj_version = 1" in project.read_text(encoding="utf-8")
