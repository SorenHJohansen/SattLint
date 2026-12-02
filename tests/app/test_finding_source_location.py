"""Source attribution of analyzer findings across every consumer.

A finding that belongs to a loaded unit names that unit's source file, so the
JSON payload, the text line, ``show``, SARIF, and the baseline all describe the
same site. These tests drive the real pipeline on a two-unit project because the
producer, not the exporter, is what has to carry the file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.application.findings import (
    AnalysisFinding,
    build_source_index,
    format_source_location,
    locate_findings,
)
from sattlint.cli.entry import run_cli
from sattlint.config._narrow import is_str_keyed_dict
from sattlint.runs import RunAnalyzerRecord, RunRecord, RunScan, RunSummary, RunTargetRecord
from sattlint.runs.baseline import load_baseline

#: Two units that declare the same local variable and one of their own. Every
#: variable is written and never read, so each unit reports the same finding
#: kind at its own declaration site.
_PROGRAM = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Shared: integer  := 0;
   {only}: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shared = 1;
      {only} = 2;

ENDDEF (*BasePicture*);
"""

_UNITS = {"Alpha": "OnlyInAlpha", "Beta": "OnlyInBeta"}

_PROJECT = """
slproj_version = 2
analyzed_programs_and_libraries = ["Alpha", "Beta"]
analyzers = ["variables"]
mode = "draft"
program_dir = "programs"
ABB_lib_dir = ""
icf_dir = ""
other_lib_dirs = []

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
"""


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    programs = tmp_path / "programs"
    programs.mkdir()
    for name, only in _UNITS.items():
        (programs / f"{name}.s").write_text(
            _PROGRAM.format(name=name, only=only),
            encoding="utf-8",
            newline="\n",
        )
    project_path = tmp_path / "demo.slproj"
    project_path.write_text(_PROJECT, encoding="utf-8")
    return project_path.resolve()


def _analyze_json(project: Path, capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--no-save", "--fail-on", "none"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    findings: list[dict[str, object]] = payload["findings"]
    return findings


def _field(finding: dict[str, object], key: str) -> str:
    value = finding[key]
    assert isinstance(value, str) and value, key
    return value


def _context(finding: dict[str, object]) -> str:
    data = finding["data"]
    assert is_str_keyed_dict(data)
    value = data["context"]
    assert isinstance(value, str) and value
    return value


def test_every_finding_names_an_existing_file_of_its_own_unit(
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    findings = _analyze_json(project, capsys)

    assert findings
    for finding in findings:
        source = Path(_field(finding, "file"))
        assert source.is_file()
        assert source.parent.name == "programs"
        assert source.stem == finding["target"]


def test_a_declaration_finding_points_at_its_declaration_line(
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    findings = _analyze_json(project, capsys)

    declarations = [finding for finding in findings if finding["kind"] == "never_read"]
    assert len(declarations) == 4
    for finding in declarations:
        line = finding["line"]
        assert isinstance(line, int)
        lines = Path(_field(finding, "file")).read_text(encoding="utf-8").splitlines()
        assert 1 <= line <= len(lines)
        assert _context(finding) in lines[line - 1]


def test_two_units_sharing_a_variable_name_keep_their_own_file(
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    findings = _analyze_json(project, capsys)

    shared = [finding for finding in findings if finding["kind"] == "never_read" and _context(finding) == "Shared"]
    assert {finding["target"] for finding in shared} == set(_UNITS)
    for finding in shared:
        assert Path(_field(finding, "file")).stem == finding["target"]


def test_sarif_carries_one_project_relative_location_per_result(
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    json_findings = _analyze_json(project, capsys)
    code = run_cli(["analyze", "--project", str(project), "--format", "sarif", "--no-save", "--fail-on", "none"])
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    results = document["runs"][0]["results"]

    assert len(results) == len(json_findings)
    sarif_sites: set[tuple[str, int, str]] = set()
    for result in results:
        locations = result["locations"]
        assert len(locations) == 1
        physical = locations[0]["physicalLocation"]
        uri = physical["artifactLocation"]["uri"]
        assert not Path(uri).is_absolute()
        assert (project.parent / uri).is_file()
        region = physical["region"]
        sarif_sites.add((uri, region["startLine"], result["message"]["text"]))

    expected = {
        (
            Path(str(finding["file"])).relative_to(project.parent).as_posix(),
            finding["line"],
            finding["message"],
        )
        for finding in json_findings
    }
    assert sarif_sites == expected


def test_show_prints_the_file_and_the_baseline_stores_it_relative(
    project: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"])
    assert code == 0
    run_id = json.loads(capsys.readouterr().out)["run_id"]
    assert isinstance(run_id, str)

    code = run_cli(["findings", "--run", run_id, "--format", "json"])
    assert code == 0
    findings = json.loads(capsys.readouterr().out)["findings"]
    declaration = next(finding for finding in findings if finding["kind"] == "never_read")
    finding_id = declaration["id"]

    code = run_cli(["show", finding_id, "--run", run_id])
    assert code == 0
    output = capsys.readouterr().out
    assert f"File:    {declaration['file']}" in output
    assert f"Line:    {declaration['line']}" in output

    code = run_cli(["baseline", "update", "--project", str(project)])
    assert code == 0
    baseline = load_baseline(project.parent / ".sattlint-baseline.json")
    assert baseline.entries
    for entry in baseline.entries:
        assert entry.file is not None
        assert not Path(entry.file).is_absolute()
        assert entry.file.startswith("programs/")
        assert (project.parent / entry.file).is_file()


def test_a_finding_without_a_file_renders_without_a_placeholder(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = RunRecord(
        run_id="project-level",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path="",
        selected_analyzers=("moduletype-usage",),
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="moduletype-usage",
                        name="Module-type usage",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="module.unused_type",
                                message="module type is never invoked",
                                module_path=("Demo",),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", lambda: (summary,))
    monkeypatch.setattr("sattlint.cli._findings.scan_runs", lambda: RunScan(summaries=(summary,)))

    def _load(_run_id: str) -> RunRecord:
        return record

    monkeypatch.setattr("sattlint.cli._findings.load_run", _load)

    code = run_cli(["findings", "--run", "project-level"])

    assert code == 0
    output = capsys.readouterr().out
    assert "[warning] Demo  Demo: Unused module type - module type is never invoked" in output
    assert "None" not in output
    assert format_source_location(file=None, line=None) is None
    assert format_source_location(file=None, line=4, column=2) == "line 4, column 2"


def _finding(**overrides: object) -> AnalysisFinding:
    values: dict[str, object] = {
        "kind": "never_read",
        "message": "written but never read",
        "module_path": ("Alpha",),
    }
    values.update(overrides)
    return AnalysisFinding(**values)  # type: ignore[arg-type]


def test_locate_findings_attributes_the_analyzed_unit_file() -> None:
    unit_file = Path("/work/programs/Alpha.s")
    index = build_source_index(unit_file=unit_file, source_files=[])

    located = locate_findings((_finding(),), index)

    # The product reports the path it was given, rendered by the host path
    # flavour, so the expectation is the same path, not a POSIX literal.
    assert located[0].file == str(unit_file)
    assert located[0].line is None


def test_locate_findings_never_guesses_between_same_named_files() -> None:
    index = build_source_index(
        unit_file=None,
        source_files=(
            Path("/work/one/programs/Shared.s"),
            Path("/work/two/programs/Shared.s"),
        ),
    )

    located = locate_findings((_finding(data={"origin_file": "Shared.s"}),), index)

    assert located[0].file is None


def test_locate_findings_resolves_a_named_declaration_file() -> None:
    declaration_file = Path("/work/libs/Types.s")
    index = build_source_index(
        unit_file=Path("/work/programs/Alpha.s"),
        source_files=(Path("/work/programs/Alpha.s"), declaration_file),
    )

    located = locate_findings((_finding(data={"origin_file": "Types.s"}),), index)

    assert located[0].file == str(declaration_file)


def test_locate_findings_keeps_a_file_the_analyzer_reported() -> None:
    index = build_source_index(unit_file="/work/programs/Alpha.s", source_files=())

    located = locate_findings((_finding(file="work/config/Demo.icf"),), index)

    assert located[0].file == "work/config/Demo.icf"


def test_locate_findings_leaves_a_project_level_finding_alone() -> None:
    index = build_source_index(unit_file=None, source_files=())

    located = locate_findings((_finding(),), index)

    assert located == (_finding(),)
