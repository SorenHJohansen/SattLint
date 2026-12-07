"""Project discovery commands: init, targets, and check."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from sattlint.cli.entry import run_cli


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_program(root: Path, name: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.x"
    path.write_text("(* module *)\n", encoding="utf-8")
    return path


def _write_draft_program(root: Path, name: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.s"
    path.write_text("(* module *)\n", encoding="utf-8")
    return path


def _write_project(
    root: Path,
    targets: list[str],
    *,
    abb: Path | None = None,
    analyzers: list[str] | None = None,
    icf_dir: str = "",
) -> Path:
    """Write a project file; path values are JSON-quoted so Windows backslashes stay literal."""
    programs = root / "programs"
    programs.mkdir(parents=True, exist_ok=True)
    project = root / ".slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(targets)}",
                f"analyzers = {json.dumps(analyzers or ['variables'])}",
                'mode = "official"',
                f"program_dir = {json.dumps(programs.as_posix())}",
                f"ABB_lib_dir = {json.dumps(str(abb or ''))}",
                f"icf_dir = {json.dumps(str(icf_dir))}",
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


def test_project_init_creates_a_minimal_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path, "Demo")

    code = run_cli(["project", "init"])

    assert code == 0
    project = tmp_path / ".slproj"
    assert project.is_file()
    raw = tomllib.loads(project.read_text(encoding="utf-8"))
    assert raw["program_dir"] == tmp_path.resolve().as_posix()
    assert "Created project" in capsys.readouterr().out
    assert run_cli(["project", "check"]) == 0
    capsys.readouterr()

    code = run_cli(["project", "targets", "--format", "json"])

    assert code == 0
    assert [target["name"] for target in json.loads(capsys.readouterr().out)["targets"]] == ["Demo"]


def test_project_init_refuses_an_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cli(["project", "init"])
    capsys.readouterr()

    code = run_cli(["project", "init", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "project_exists"


def test_project_init_infers_draft_mode_for_only_s_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_draft_program(tmp_path, "Mixer")

    code = run_cli(["project", "init", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "draft"
    assert "official mode reads only .x" in payload["mode_reason"]
    assert 'mode = "draft"' in (tmp_path / ".slproj").read_text(encoding="utf-8")
    assert run_cli(["project", "targets", "--format", "json"]) == 0
    assert [target["name"] for target in json.loads(capsys.readouterr().out)["targets"]] == ["Mixer"]


def test_project_init_keeps_official_mode_for_only_x_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path, "Demo")

    code = run_cli(["project", "init"])

    assert code == 0
    output = capsys.readouterr().out
    assert "Created project" in output
    assert "Mode: official (Only .x source files were found" in output
    assert 'mode = "official"' in (tmp_path / ".slproj").read_text(encoding="utf-8")


def test_project_init_uses_draft_mode_for_a_mixed_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path, "Mixer")
    _write_draft_program(tmp_path, "Mixer")
    _write_draft_program(tmp_path, "DraftOnly")

    code = run_cli(["project", "init", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "draft"
    assert "draft mode reads both" in payload["mode_reason"]


def test_project_init_keeps_official_mode_for_an_empty_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    code = run_cli(["project", "init", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "official"
    assert "No .s or .x source files were found" in payload["mode_reason"]


def test_project_init_creates_a_named_directory_for_a_bare_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    code = run_cli(["project", "init", "NewProject"])

    assert code == 0
    project = tmp_path / "NewProject" / ".slproj"
    assert project.is_file()
    assert not (tmp_path / "NewProject.slproj").exists()
    assert str(project) in capsys.readouterr().out


def test_project_init_writes_an_explicit_slproj_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    code = run_cli(["project", "init", "nested/Proj.slproj"])

    assert code == 0
    project = tmp_path / "nested" / "Proj.slproj"
    assert project.is_file()
    assert str(project) in capsys.readouterr().out


def test_project_init_refuses_a_bare_path_that_is_an_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    existing = tmp_path / "notes.txt"
    existing.write_text("notes\n", encoding="utf-8")

    code = run_cli(["project", "init", "notes.txt", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "project_path_invalid"
    assert "exists and is not a directory" in error["message"]


def test_project_targets_reports_the_mode_and_ignored_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    programs = tmp_path / "programs"
    _write_draft_program(programs, "One")
    _write_draft_program(programs, "Two")
    _write_project(tmp_path, ["One"])

    code = run_cli(["project", "targets", "--format", "json"])

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "official"
    assert [Path(path).name for path in payload["ignored_files"]] == ["One.s", "Two.s"]
    assert "2 .s file(s) ignored because mode is official; use mode = draft." in payload["warnings"]


def test_project_targets_reports_kind_and_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    _write_program(programs, "Demo")
    _write_program(libraries, "Shared")
    _write_project(tmp_path, ["Demo", "Shared"], abb=libraries)

    code = run_cli(["project", "targets", "--format", "json"])

    assert code == 0
    targets = json.loads(capsys.readouterr().out)["targets"]
    assert [(target["name"], target["kind"]) for target in targets] == [
        ("Demo", "program"),
        ("Shared", "library"),
    ]


def test_project_targets_reports_a_duplicate_unit_as_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    _write_program(programs, "Demo")
    _write_program(libraries, "Demo")
    _write_project(tmp_path, [], abb=libraries)

    code = run_cli(["project", "targets", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["errors"] == []
    duplicate_warnings = [warning for warning in payload["warnings"] if "provided by both" in warning]
    assert len(duplicate_warnings) == 1
    warning = duplicate_warnings[0]
    assert "program root 'programs'" in warning
    assert "library root 'libraries'" in warning
    assert "The loader uses 'programs'" in warning


def test_project_check_treats_a_duplicate_unit_as_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    _write_program(programs, "Demo")
    _write_program(libraries, "Demo")
    _write_project(tmp_path, [], abb=libraries)

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["errors"] == []
    assert any("provided by both" in warning for warning in payload["warnings"])


def test_project_check_fails_when_a_target_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path, ["Missing"])

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert any("Missing" in error for error in payload["errors"])


def test_project_check_accepts_a_valid_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(tmp_path, ["Demo"])

    code = run_cli(["project", "check"])

    assert code == 0
    assert "Result:  ok" in capsys.readouterr().out


def test_project_check_warns_about_a_repeated_target_without_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(tmp_path, ["Demo", "Demo"])

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["target_count"] == 1
    duplicate_warnings = [warning for warning in payload["warnings"] if "Duplicate target" in warning]
    assert duplicate_warnings == [
        "Duplicate target in analyzed_programs_and_libraries: "
        "'Demo' and 'Demo' name one unit; the spelling 'Demo' is kept."
    ]


def test_project_check_warns_about_a_case_only_repeated_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(tmp_path, ["Demo", "demo"])

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    duplicate_warnings = [warning for warning in payload["warnings"] if "Duplicate target" in warning]
    assert duplicate_warnings == [
        "Duplicate target in analyzed_programs_and_libraries: "
        "'Demo' and 'demo' name one unit; the spelling 'Demo' is kept."
    ]


def test_project_check_text_reports_ok_with_warnings_for_a_repeated_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(tmp_path, ["Demo", "Demo"])

    code = run_cli(["project", "check"])

    assert code == 0
    assert "Result:  ok (warnings)" in capsys.readouterr().out


def test_project_check_does_not_warn_about_distinct_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_program(tmp_path / "programs", "Other")
    _write_project(tmp_path, ["Demo", "Other"])

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert not [warning for warning in payload["warnings"] if "Duplicate target" in warning]


def test_project_show_and_targets_report_the_same_target_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(tmp_path, ["Demo", "demo"])

    assert run_cli(["project", "show", "--format", "json"]) == 0
    shown = json.loads(capsys.readouterr().out)["project"]["targets"]
    assert run_cli(["project", "targets", "--format", "json"]) == 0
    discovered = json.loads(capsys.readouterr().out)["targets"]

    assert len(shown) == len(discovered) == 1


def test_project_check_reports_a_limit_above_the_user_ceiling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    project = _write_project(tmp_path, ["Demo"])
    with project.open("a", encoding="utf-8") as handle:
        handle.write("\n[analysis]\nsource_byte_limit = 2000000000\n")

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    notices = [warning for warning in payload["warnings"] if "source_byte_limit_ceiling" in warning]
    assert len(notices) == 1
    assert "2000000000" in notices[0]
    assert "268435456" in notices[0]


def test_project_check_requires_icf_dir_when_the_analyzer_is_selected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_program(tmp_path / "programs", "Demo")
    _write_project(
        tmp_path,
        ["Demo"],
        analyzers=["icf"],
        icf_dir="missing-icf",
    )

    code = run_cli(["project", "check", "--format", "json"])

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert any("icf_dir" in error for error in payload["errors"])
