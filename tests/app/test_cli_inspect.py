# pyright: reportPrivateUsage=false
"""Headless ``sattlint inspect`` queries over a loaded target."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, cast

import pytest

from sattlint.application.inspect import (
    InspectTarget,
    _FactsCollector,
    _InstanceResolver,
    _resolve_entry_file,
    _source_literal,
)
from sattlint.cli import _inspect as inspect_module
from sattlint.cli._inspect import _location, _selected_target_name
from sattlint.cli._output import CliError
from sattlint.cli.entry import build_cli_parser, run_cli
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    MappingSource,
    ParameterMapping,
    Variable,
    VarRef,
    parse_source_text,
)

pytestmark = pytest.mark.unit

_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   PumpType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Speed: real;
   LOCALVARIABLES
      Running: boolean  := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Running = Speed > 0.0;
   ENDDEF (*PumpType*);
   DirType = MODULEDEFINITION DateCode_ 4
   MODULEPARAMETERS
      InValue: real;
      OutValue: real;
      IoValue: real;
      Unused: real;
   LOCALVARIABLES
      Scratch: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK DirEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OutValue = InValue;
      IoValue = IoValue + Scratch;
   ENDDEF (*DirType*);

LOCALVARIABLES
   SpeedRef: real  := 50.0;
   Status: integer := 0;

SUBMODULES
   Pump Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => SpeedRef);
   LiteralPump Invocation
      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => 12.5);
   GlobalPump Invocation
      ( 0.0 , 0.5 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => GLOBAL SpeedRef);
   DirPump Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DirType (
      InValue => SpeedRef,
      OutValue => GLOBAL SpeedRef,
      IoValue => 1.0,
      Unused => 2.0);
   Ghost Invocation
      ( 0.5 , 0.5 , 0.0 , 0.5 , 0.5
       ) : MissingType;
   Plain Invocation
      ( 0.0 , 0.0 , 0.0 , 0.3 , 0.3
       ) : MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Input: real;
   LOCALVARIABLES
      Local: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*Plain*);
   View Invocation
      ( 0.0 , 0.0 , 0.0 , 0.3 , 0.3
       ) : MODULEDEFINITION DateCode_ 3 (Frame_Module)
   LOCALVARIABLES
      ViewValue: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK ViewEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ViewValue = 1;
   ENDDEF (*View*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Status = ABS(Status);
ENDDEF (*BasePicture*);
"""


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cache_home = tmp_path / "cache"
    config_home = tmp_path / "config"
    cache_home.mkdir()
    config_home.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))


def _write_project(tmp_path: Path, *, source: str = _PROGRAM, name: str = "Demo") -> Path:
    programs = tmp_path / "programs"
    programs.mkdir(exist_ok=True)
    (programs / f"{name}.x").write_text(source, encoding="utf-8")
    project = tmp_path / "demo.slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                f'analyzed_programs_and_libraries = ["{name}"]',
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
            ]
        ),
        encoding="utf-8",
    )
    return project


def _inspect(capsys: pytest.CaptureFixture[str], project: Path, *args: str) -> tuple[int, Any]:
    code = run_cli(["inspect", *args, "--project", str(project), "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def test_inspect_modules_lists_instances_inline_modules_and_origins(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)

    code, payload = _inspect(capsys, project, "modules", "--target", "demo")

    assert code == 0
    assert payload["target"] == "Demo"
    assert payload["count"] == len(payload["records"])
    assert all("TypeDef:" not in record["module_path"] for record in payload["records"])
    by_path = {".".join(record["module_path"]): record for record in payload["records"]}
    assert by_path["Demo.Pump"]["kind"] == "moduletype_instance"
    assert by_path["Demo.Pump"]["moduletype_name"] == "PumpType"
    assert by_path["Demo.Pump"]["moduletype_origin_file"] == "Demo.x"
    assert by_path["Demo.Pump"]["mappings"][0]["declared_datatype"] == "real"
    assert by_path["Demo.Plain"]["kind"] == "single_module"
    assert by_path["Demo.View"]["kind"] == "frame_module"
    assert by_path["Demo.Ghost"]["moduletype_name"] == "MissingType"
    assert by_path["Demo.Ghost"]["moduletype_origin_file"] is None
    assert by_path["Demo.Ghost"]["mappings"] == []

    code, payload = _inspect(
        capsys,
        project,
        "modules",
        "--target",
        "Demo",
        "--module",
        "Demo.View",
        "--limit",
        "1",
    )
    assert code == 0
    assert [record["instance_name"] for record in payload["records"]] == ["View"]
    assert payload["module_filter"] == ["Demo.View"]


def test_inspect_mappings_resolves_literal_global_and_filter(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)

    code, payload = _inspect(capsys, project, "mappings", "--target", "Demo")
    assert code == 0
    by_owner = {record["instance_name"]: record for record in payload["records"]}
    assert by_owner["Pump"]["source_kind"] == "variable"
    assert by_owner["Pump"]["source"] == "SpeedRef"
    assert by_owner["Pump"]["source_datatype"] == "real"
    assert by_owner["Pump"]["target_direction"] == "input"
    assert by_owner["LiteralPump"]["source_kind"] == "literal"
    assert by_owner["LiteralPump"]["source_literal"] == 12.5
    assert by_owner["GlobalPump"]["source_kind"] == "global"
    assert by_owner["GlobalPump"]["is_global"] is True
    directions = {
        record["target"]: record["target_direction"]
        for record in payload["records"]
        if record["instance_name"] == "DirPump"
    }
    assert directions == {
        "InValue": "input",
        "OutValue": "output",
        "IoValue": "inout",
        "Unused": "unknown",
    }

    code, payload = _inspect(
        capsys,
        project,
        "mappings",
        "--target",
        "Demo",
        "--module",
        "Demo/LiteralPump.*",
    )
    assert code == 0
    assert [record["instance_name"] for record in payload["records"]] == ["LiteralPump"]
    assert payload["module_filter"] == ["Demo/LiteralPump.*"]

    code, payload = _inspect(capsys, project, "mappings", "--target", "Demo", "--limit", "1")
    assert code == 0
    assert payload["count"] == 1
    assert len(payload["records"]) == 1

    code, payload = _inspect(capsys, project, "mappings", "--target", "Demo", "--module", ".")
    assert code == 2
    assert payload["error"]["code"] == "invalid_filter"


def test_inspect_mappings_on_a_program_without_mappings_returns_empty(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Empty"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Value: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    project = _write_project(tmp_path, source=source, name="Empty")

    code, payload = _inspect(capsys, project, "mappings", "--target", "Empty")

    assert code == 0
    assert payload["records"] == []


def test_inspect_symbol_references_and_calls_from_snapshot(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    project = _write_project(tmp_path)

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "SpeedRef")
    assert code == 0
    assert payload["query"] == "SpeedRef"
    symbol = payload["records"][0]
    assert symbol["canonical_path"] == "Demo.SpeedRef"
    assert symbol["datatype"] == "real"
    assert symbol["initializer"] == "50.0"
    assert symbol["line"] > 0
    assert symbol["column"] > 0

    code, payload = _inspect(capsys, project, "references", "--target", "Demo", "--name", "SpeedRef")
    assert code == 0
    assert payload["count"] >= 1
    reference = payload["records"][0]
    assert reference["canonical_path"].casefold() == "demo.speedref"
    assert reference["text"]
    assert reference["line"] > 0 and reference["column"] > 0

    code, payload = _inspect(capsys, project, "calls", "--target", "Demo", "--name", "ABS")
    assert code == 0
    call = payload["records"][0]
    assert call["name"] == "ABS"
    assert call["module_path"] == ["Demo"]
    assert call["parameters"][0]["name"] == "Argument"

    code, payload = _inspect(capsys, project, "calls", "--target", "Demo")
    assert code == 0
    assert payload["query"] == ""
    assert any(record["name"] == "ABS" for record in payload["records"])


def test_inspect_limit_and_unresolved_symbol_errors(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    project = _write_project(tmp_path)

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "SpeedRef", "--limit", "0")
    assert code == 0
    assert payload["records"] == []

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "NoSuchName")
    assert code == 2
    assert payload["error"]["code"] == "symbol_not_found"

    code, payload = _inspect(capsys, project, "references", "--target", "Demo", "--name", "NoSuchName")
    assert code == 2
    assert payload["error"]["code"] == "symbol_not_found"


def test_inspect_modules_ndjson_and_text_cover_all_output_formats(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)

    code = run_cli(["inspect", "modules", "--project", str(project), "--target", "Demo", "--format", "ndjson"])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0
    assert lines[0]["record_type"] == "envelope"
    assert lines[0]["command"] == "inspect modules"
    assert "records" not in lines[0]
    assert all(line["record_type"] == "record" for line in lines[1:])

    for subcommand, extra in (
        ("symbol", ("--name", "SpeedRef")),
        ("references", ("--name", "SpeedRef")),
        ("calls", ("--name", "ABS")),
        ("modules", ()),
        ("mappings", ()),
    ):
        code = run_cli(
            ["inspect", subcommand, "--project", str(project), "--target", "Demo", "--format", "text", *extra]
        )
        assert code == 0
        output = capsys.readouterr().out
        assert "Project:" in output
        assert "Target: Demo" in output


def test_inspect_reports_project_and_target_errors(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    project = _write_project(tmp_path)

    code = run_cli(
        ["inspect", "symbol", "--project", str(project), "--target", "Nope", "--name", "X", "--format", "json"]
    )
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "unknown_target"

    code = run_cli(
        ["inspect", "symbol", "--project", str(tmp_path / "absent.slproj"), "--target", "Demo", "--name", "X"]
    )
    assert code == 2
    assert "Project file not found" in capsys.readouterr().err

    code = run_cli(["inspect", "symbol", "--project", str(project), "--target", "  ", "--name", "X"])
    assert code == 2
    assert "--target must not be empty." in capsys.readouterr().err

    code = run_cli(["inspect", "symbol", "--project", str(project), "--target", "Demo", "--name", "  "])
    assert code == 2
    assert "--name must not be empty." in capsys.readouterr().err

    code = run_cli(["inspect", "modules", "--project", str(project), "--target", "Demo", "--module", " "])
    assert code == 2
    assert "--module must not be empty." in capsys.readouterr().err


def test_inspect_uses_configured_target_error_for_empty_target_list_without_targets(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)
    project.write_text(project.read_text(encoding="utf-8").replace('["Demo"]', "[]"), encoding="utf-8")

    code = run_cli(["inspect", "modules", "--project", str(project), "--target", "Demo", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "unknown_target"


def test_inspect_load_failure_is_a_cli_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    project = _write_project(tmp_path, source="not a valid program\n", name="Broken")

    code = run_cli(["inspect", "modules", "--project", str(project), "--target", "Broken", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "target_load_failed"


def test_inspect_parser_options() -> None:
    parser = build_cli_parser()

    args = parser.parse_args(
        [
            "inspect",
            "mappings",
            "--target",
            "Demo",
            "--module",
            "Demo.A",
            "--limit",
            "2",
            "--refresh-ast",
            "--format",
            "ndjson",
        ]
    )
    assert args.command == "inspect"
    assert args.inspect_command == "mappings"
    assert args.target == "Demo"
    assert args.module == ["Demo.A"]
    assert args.limit == 2
    assert args.refresh_ast is True
    assert args.format == "ndjson"


def test_inspect_reports_ambiguous_project_and_quiet_runs_cleanly(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)
    second = tmp_path / "second.slproj"
    second.write_text(project.read_text(encoding="utf-8"), encoding="utf-8")

    code = run_cli(["inspect", "modules", "--project", str(tmp_path), "--target", "Demo", "--format", "json"])
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "project_ambiguous"

    code = run_cli(
        ["inspect", "symbol", "--project", str(project), "--target", "Demo", "--name", "SpeedRef", "--quiet"]
    )
    assert code == 0
    assert "SpeedRef" in capsys.readouterr().out


def test_inspect_rejects_an_unknown_subcommand_reached_directly(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    args = argparse.Namespace(
        inspect_command="bogus",
        project=str(project),
        target="Demo",
        format="json",
        output=None,
        quiet=False,
        refresh_ast=False,
    )

    with pytest.raises(CliError) as excinfo:
        inspect_module.run_inspect(args)

    assert excinfo.value.code == "usage_error"


def test_inspect_helper_fallbacks_cover_source_paths_mapping_and_selection(
    tmp_path: Path,
) -> None:
    base_picture = parse_source_text(_PROGRAM)
    workspace = tmp_path / "workspace"
    graph = ProjectGraph()
    graph.source_files.add(tmp_path / "A.x")
    graph.source_files.add(tmp_path / "Demo.x")

    assert _resolve_entry_file("Demo", base_picture, graph, workspace) == tmp_path / "Demo.x"
    assert _resolve_entry_file("Missing", base_picture, ProjectGraph(), workspace) == workspace / "Missing.s"

    target = InspectTarget(
        target_name="Demo",
        base_picture=base_picture,
        graph=ProjectGraph(),
        entry_file=tmp_path / "Demo.x",
        workspace_root=workspace,
    )
    resolver = _InstanceResolver(base_picture, ProjectGraph())
    collector = _FactsCollector(target, resolver)

    mapping = ParameterMapping(
        target=VarRef(name="Input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(name="SpeedRef"),
    )
    unknown_source = ParameterMapping(
        target=VarRef(name="NoFormal"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
    )
    records = collector._mapping_records(
        [mapping, unknown_source],
        formal_parameters=[Variable(name="Input", datatype="real")],
        module_path=("Demo", "Plain"),
        instance_name="Plain",
        moduletype_name=None,
        env_chain=({},),
        resolver=None,
        moduletype=None,
        source_file="Demo.x",
    )
    assert records[0].target_direction == "unknown"
    assert records[0].source_datatype is None
    assert records[0].line is None and records[0].column is None
    assert records[1].source_kind == "unknown"
    assert records[1].declared_datatype is None
    assert _source_literal(object())


def test_inspect_text_output_handles_location_without_column() -> None:
    assert _location("Demo.x", 4, None) == "Demo.x:4"
    assert _location(None, 3, None) == "line 3"
    assert _location("", 3, 2) == "line 3:2"


def test_inspect_target_selection_skips_blank_and_reports_empty_config() -> None:
    cfg = cast(
        ConfigDict,
        {"analyzed_programs_and_libraries": ["   ", "Demo"]},
    )
    assert _selected_target_name(cfg) == "Demo"
    empty = cast(ConfigDict, {"analyzed_programs_and_libraries": ["  "]})
    with pytest.raises(CliError) as excinfo:
        _selected_target_name(empty)
    assert excinfo.value.code == "no_targets"
