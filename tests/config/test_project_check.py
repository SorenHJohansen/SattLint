"""``project check`` hands validation the project's analyzer selection.

The selection decides whether an optional directory is required, and it is not a
persisted configuration key, so the table validation receives is a plain
mapping rather than the typed configuration view.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from sattlint.cli import commands as commands_module
from sattlint.cli.entry import run_cli
from sattlint.config.validation import VALID_TOP_LEVEL_CONFIG_KEYS, ConfigValidationResult


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_project_with_icf(root: Path) -> Path:
    """A project that selects the ICF checks while its directory is missing."""
    programs = root / "programs"
    programs.mkdir(parents=True, exist_ok=True)
    (programs / "Demo.x").write_text("(* module *)\n", encoding="utf-8")
    project = root / ".slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(['Demo'])}",
                f"analyzers = {json.dumps(['icf'])}",
                'mode = "official"',
                'program_dir = "programs"',
                'ABB_lib_dir = ""',
                'icf_dir = "missing-icf"',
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


def test_project_check_validates_with_the_project_analyzer_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project_with_icf(tmp_path)
    captured: list[Mapping[str, object]] = []
    validate = commands_module.validate_loaded_config

    def record(cfg: Mapping[str, object]) -> ConfigValidationResult:
        captured.append(cfg)
        return validate(cfg)

    monkeypatch.setattr(commands_module, "validate_loaded_config", record)

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 1
    assert len(captured) == 1
    assert captured[0]["analyzers"] == ["icf"]
    assert "analyzers" not in VALID_TOP_LEVEL_CONFIG_KEYS
