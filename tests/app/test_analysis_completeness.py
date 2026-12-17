"""Analysis completeness: what a run analyzed, and what it did not.

A target the parser only partly understood, or that never loaded at all, must
not read as clean. These tests pin the analyze payload block, the text section,
and the exit codes that stay unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.application.checks import (
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    TargetCompleteness,
)
from sattlint.cli.entry import run_cli
from sattlint.models.load_diagnostics import SuppressedParserDiagnostic

_CAPACITIES = {"identstring": 15, "tagstring": 30, "string": 40, "linestring": 80, "maxstring": 140}

_PROGRAM_HEADER = """"Syntax version 2.23, date: 2026-02-02-11:05:04.749 N"
"Original file date: ---"
"Program date: 2026-02-02-11:05:04.749, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   vStored: integer;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
"""

_PROGRAM_FOOTER = "\nENDDEF (*BasePicture*);\n"

_MODULE_CODE = """ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      vMissing = 1;
"""


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep config, caches, and run history inside the test."""
    cache_home = tmp_path / "xdg-cache"
    config_home = tmp_path / "xdg-config"
    cache_home.mkdir()
    config_home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    return cache_home


def _program_body(name: str, *, undeclared: bool) -> str:
    body = _PROGRAM_HEADER.format(name=name)
    if undeclared:
        body += _MODULE_CODE
    return body + _PROGRAM_FOOTER


def _write_program(directory: Path, name: str, *, undeclared: bool = False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.s"
    path.write_text(_program_body(name, undeclared=undeclared), encoding="utf-8")
    return path


def _write_project(root: Path, *, targets: list[str]) -> Path:
    project = root / "demo.slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f"analyzed_programs_and_libraries = {json.dumps(targets)}",
                'analyzers = ["variables"]',
                'mode = "draft"',
                f"program_dir = {json.dumps((root / 'programs').as_posix())}",
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                *(f"{key} = {value}" for key, value in _CAPACITIES.items()),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return project


def _analyze(capsys: pytest.CaptureFixture[str], project: Path, *extra: str, output_format: str = "json"):
    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            output_format,
            "--fail-on",
            "none",
            *extra,
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_an_undeclared_variable_is_counted_in_json_and_named_in_text(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    code, out, _err = _analyze(capsys, project)
    payload = json.loads(out)

    assert code == 0
    completeness = payload["summary"]["completeness"]
    assert completeness["analyzed"] == ["Undef"]
    assert completeness["failed"] == []
    assert completeness["suppressed_parser_diagnostics"] == {"UNDEFINED_VARIABLE": 1}
    assert completeness["unavailable_libraries"] == []

    code, out, _err = _analyze(capsys, project, output_format="text")
    assert code == 0
    assert "Completeness: 1 of 1 target(s) analyzed." in out
    assert "Parser diagnostics accepted without a finding: undefined name: 1" in out
    assert "UNDEFINED_VARIABLE" not in out
    assert "not a clean result" not in out


def test_an_undeclared_variable_leaves_the_exit_code_with_the_findings(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "any", "--no-cache"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["summary"]["completeness"]["suppressed_parser_diagnostics"] == {"UNDEFINED_VARIABLE": 1}
    assert code == 1


def test_include_parser_diagnostics_adds_site_records_only_when_requested(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    code, out, _err = _analyze(capsys, project, "--no-cache")
    default_payload = json.loads(out)
    assert code == 0
    assert "parser_diagnostics" not in default_payload

    code, out, _err = _analyze(capsys, project, "--no-cache", "--include-parser-diagnostics")
    payload = json.loads(out)
    assert code == 0
    assert payload["parser_diagnostics"] == [
        {
            "target": "Undef",
            "program": "Undef",
            "code": "UNDEFINED_VARIABLE",
            "file": str(programs / "Undef.s"),
            "library": "programs",
            "line": 15,
            "column": 7,
            "message": "Assignment to undefined variable 'vMissing'",
        }
    ]

    code, out, _err = _analyze(
        capsys,
        project,
        "--no-cache",
        "--include-parser-diagnostics",
        output_format="text",
    )
    assert code == 0
    assert "Parser diagnostics accepted without a finding (1):" in out
    assert "[Undef] Undef" in out
    assert "undefined name - Assignment to undefined variable 'vMissing'" in out


def test_include_parser_diagnostics_is_empty_when_the_target_is_clean(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Healthy")
    project = _write_project(tmp_path, targets=["Healthy"])

    code, out, _err = _analyze(capsys, project, "--no-cache", "--include-parser-diagnostics")
    payload = json.loads(out)

    assert code == 0
    assert payload["parser_diagnostics"] == []

    code, out, _err = _analyze(
        capsys,
        project,
        "--no-cache",
        "--include-parser-diagnostics",
        output_format="text",
    )
    assert code == 0
    assert "Parser diagnostics accepted without a finding" not in out


def test_include_parser_diagnostics_rejects_sarif_output(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    code = run_cli(
        [
            "analyze",
            "--project",
            str(project),
            "--format",
            "sarif",
            "--include-parser-diagnostics",
        ]
    )

    assert code == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "usage_error"


def test_include_parser_diagnostics_details_survive_a_warm_run(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    cold_code, cold_out, _err = _analyze(capsys, project, "--include-parser-diagnostics")
    warm_code, warm_out, _err = _analyze(capsys, project, "--include-parser-diagnostics")
    cold = json.loads(cold_out)
    warm = json.loads(warm_out)

    assert cold_code == warm_code == 0
    assert warm["summary"]["completeness"]["analyzed_from_cache"] == ["Undef"]
    assert warm["parser_diagnostics"] == cold["parser_diagnostics"]
    assert warm["parser_diagnostics"]


def test_include_parser_diagnostics_text_omits_a_missing_location(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=["Demo"])
    detail = SuppressedParserDiagnostic(
        code="UNDEFINED_VARIABLE",
        message="Reference to undefined variable 'vMissing'",
        program="Demo",
    )
    result = ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(ChecksAnalyzerResult(key="variables", name="Variable issues", status="completed"),),
            ),
        ),
        selected_analyzers=("variables",),
        completeness=(
            TargetCompleteness(
                target_name="Demo",
                suppressed_diagnostics={"UNDEFINED_VARIABLE": 1},
                suppressed_diagnostic_details=(detail,),
            ),
        ),
    )

    def _fake_collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect)

    code, out, _err = _analyze(
        capsys,
        project,
        "--include-parser-diagnostics",
        output_format="text",
    )

    assert code == 0
    assert "Parser diagnostics accepted without a finding (1):" in out
    assert "  - [Demo] Demo: undefined name - Reference to undefined variable 'vMissing'" in out


def test_a_healthy_project_has_zero_counts_and_no_text_section(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Healthy")
    project = _write_project(tmp_path, targets=["Healthy"])

    code, out, _err = _analyze(capsys, project)
    payload = json.loads(out)

    assert code == 0
    completeness = payload["summary"]["completeness"]
    assert completeness["analyzed"] == ["Healthy"]
    assert completeness["failed"] == []
    assert completeness["suppressed_parser_diagnostics"] == {}
    assert completeness["unavailable_libraries"] == []
    assert completeness["analyzed_from_cache"] == []

    code, out, _err = _analyze(capsys, project, output_format="text")
    assert code == 0
    assert "Completeness" not in out

    # A warm run has no new parser diagnostics to recount, and a target with
    # nothing to report must still not add a section.
    code, out, _err = _analyze(capsys, project)
    warm = json.loads(out)["summary"]["completeness"]
    assert code == 0
    assert warm["analyzed_from_cache"] == ["Healthy"]
    assert warm["suppressed_parser_diagnostics"] == {}

    code, out, _err = _analyze(capsys, project, output_format="text")
    assert code == 0
    assert "Completeness" not in out


def test_one_failed_and_one_good_target_report_both_and_say_the_failure_was_not_analyzed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Good")
    _write_program(programs, "Bad")
    (programs / "Bad.l").write_text("Missing\n", encoding="utf-8")
    project = _write_project(tmp_path, targets=["Good", "Bad"])

    code, out, _err = _analyze(capsys, project)
    payload = json.loads(out)

    assert code == 2
    completeness = payload["summary"]["completeness"]
    assert completeness["analyzed"] == ["Good"]
    assert [entry["target"] for entry in completeness["failed"]] == ["Bad"]
    assert completeness["failed"][0]["kind"] == "load"
    assert "missing code file" in completeness["failed"][0]["reason"]
    assert completeness["suppressed_parser_diagnostics"] == {}

    code, out, _err = _analyze(capsys, project, output_format="text")
    assert code == 2
    assert "Completeness: 1 of 2 target(s) analyzed." in out
    assert "A failed target was not analyzed, so it produced no findings; that is not a clean result." in out
    assert "  - Bad (load): " in out


def test_suppressed_counts_are_summed_across_targets(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "First", undeclared=True)
    _write_program(programs, "Second", undeclared=True)
    project = _write_project(tmp_path, targets=["First", "Second"])

    code, out, _err = _analyze(capsys, project)
    payload = json.loads(out)

    assert code == 0
    completeness = payload["summary"]["completeness"]
    assert completeness["analyzed"] == ["First", "Second"]
    assert completeness["suppressed_parser_diagnostics"] == {"UNDEFINED_VARIABLE": 2}


def test_a_warm_run_keeps_the_counts_it_reported_from_the_cache(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    programs = tmp_path / "programs"
    _write_program(programs, "Undef", undeclared=True)
    project = _write_project(tmp_path, targets=["Undef"])

    cold_code, cold_out, _err = _analyze(capsys, project)
    warm_code, warm_out, _err = _analyze(capsys, project)

    cold = json.loads(cold_out)["summary"]["completeness"]
    warm = json.loads(warm_out)["summary"]["completeness"]
    assert cold_code == warm_code == 0
    assert cold["analyzed_from_cache"] == []
    assert warm["analyzed_from_cache"] == ["Undef"]
    assert warm["suppressed_parser_diagnostics"] == cold["suppressed_parser_diagnostics"] == {"UNDEFINED_VARIABLE": 1}


def test_an_unavailable_library_is_reported_in_json_and_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "programs").mkdir()
    project = _write_project(tmp_path, targets=["Partial"])

    result = ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="Partial",
                is_library=False,
                analyzers=(ChecksAnalyzerResult(key="variables", name="Variable issues", status="completed"),),
            ),
        ),
        selected_analyzers=("variables",),
        completeness=(
            TargetCompleteness(
                target_name="Partial",
                suppressed_diagnostics={"UNKNOWN_DATATYPE_NAME": 3},
                unavailable_libraries=("MISSINGVENDORLIB",),
            ),
        ),
    )

    def _fake_collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    monkeypatch.setattr("sattlint.cli.commands.collect_checks_result", _fake_collect)

    code, out, _err = _analyze(capsys, project)
    payload = json.loads(out)

    assert code == 0
    completeness = payload["summary"]["completeness"]
    assert completeness["analyzed"] == ["Partial"]
    assert completeness["unavailable_libraries"] == ["MISSINGVENDORLIB"]
    assert completeness["suppressed_parser_diagnostics"] == {"UNKNOWN_DATATYPE_NAME": 3}

    code, out, _err = _analyze(capsys, project, output_format="text")
    assert code == 0
    assert "Library could not be loaded: MISSINGVENDORLIB" in out
    assert "unknown datatype name: 3" in out
    assert "UNKNOWN_DATATYPE_NAME" not in out
