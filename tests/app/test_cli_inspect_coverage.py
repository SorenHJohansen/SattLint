# pyright: reportPrivateUsage=false
"""Focused behavior tests for the inspect queries and CLI symbol payloads."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from sattlint.application import inspect as inspect_module
from sattlint.application.inspect import (
    InspectTarget,
    MappingSourceKind,
    _contract_directions,
    _mapping_records_for_instance,
    _normalized_module_path,
    _ReferencePicker,
    _source_fields,
    _source_file_for_instance,
    definition_canonical_path,
    find_calls,
    find_definitions,
    find_references,
    load_inspect_target,
)
from sattlint.cli._inspect import _initializer_text, _module_path, _symbol_kind
from sattlint.cli.entry import run_cli
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    MappingSourceKind as ParserMappingSourceKind,
)
from sattlint.parser_api import (
    SattLineProgram,
    SattLineProject,
    SymbolKind,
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
   RecType = RECORD DateCode_ 1
      Flag "state flag": boolean OpSave := True;
   ENDDEF (*RecType*);
TYPEDEFINITIONS
   PumpType = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Speed: real;
   LOCALVARIABLES
      Running: boolean := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Eq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Running = Speed > 0.0;
   ENDDEF (*PumpType*);

LOCALVARIABLES
   SpeedRef: real := 50.0;
   Status: integer := 0;
   RecVar: RecType;

SUBMODULES
   Pump Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => SpeedRef);
   Ghost Invocation
      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5
       ) : MissingType (
      Speed => SpeedRef);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Status = ABS(Status);
      Status = SIN(Status);
      Status = MissingFunc(Status);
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


def _write_project(tmp_path: Path) -> Path:
    programs = tmp_path / "programs"
    programs.mkdir(exist_ok=True)
    (programs / "Demo.x").write_text(_PROGRAM, encoding="utf-8")
    project = tmp_path / "demo.slproj"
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
            ]
        ),
        encoding="utf-8",
    )
    return project


def _inspect(capsys: pytest.CaptureFixture[str], project: Path, *args: str) -> tuple[int, Any]:
    code = run_cli(["inspect", *args, "--project", str(project), "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def _target(tmp_path: Path) -> InspectTarget:
    picture = parse_source_text(_PROGRAM)
    program = SattLineProgram(name="Demo", code=picture, source_path=tmp_path / "Demo.x")
    project = SattLineProject.from_programs({"Demo": program})
    return InspectTarget(
        target_name="Demo",
        base_picture=picture,
        graph=ProjectGraph(),
        entry_file=tmp_path / "Demo.x",
        workspace_root=tmp_path,
        project=project,
    )


def test_load_inspect_target_reports_a_missing_parser_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    picture = parse_source_text(_PROGRAM)

    def _fake_load(*_args: object, **_kwargs: object) -> tuple[object, ProjectGraph]:
        return picture, ProjectGraph()

    monkeypatch.setattr(inspect_module, "load_project", _fake_load)

    with pytest.raises(RuntimeError, match="Inspect load did not retain a parser project for 'Demo'"):
        load_inspect_target(cast(ConfigDict, {}), "Demo")


def test_normalized_module_path_keeps_a_leading_typedef_segment() -> None:
    assert _normalized_module_path(("TypeDef:RecType", "Inner")) == ("RecType", "Inner")
    assert _normalized_module_path(("TypeDef:RecType",)) == ("RecType",)
    assert _normalized_module_path(("Demo", "TypeDef:RecType", "Inner")) == ("RecType", "Inner")


def test_definition_canonical_path_projects_a_record_field(tmp_path: Path) -> None:
    target = _target(tmp_path)
    field = next(
        definition
        for definition in target.index.definitions
        if definition.kind is SymbolKind.FIELD and definition.name == "Flag"
    )

    assert definition_canonical_path(field) == "RecType.Flag"


def test_find_definitions_handles_blank_queries_and_direct_canonical_paths(tmp_path: Path) -> None:
    target = _target(tmp_path)
    status = next(
        definition
        for definition in target.index.definitions
        if definition.kind is SymbolKind.VARIABLE and definition.name == "Status"
    )

    assert find_definitions(target, "   ") == ()
    assert find_definitions(target, definition_canonical_path(status)) == (status,)


def test_find_references_and_calls_apply_filters_and_limits(tmp_path: Path) -> None:
    target = _target(tmp_path)
    status = next(
        definition
        for definition in target.index.definitions
        if definition.kind is SymbolKind.VARIABLE and definition.name == "Status"
    )

    references = find_references(target, status)
    limited_references = find_references(target, status, limit=1)
    assert len(references) > 1
    assert len(limited_references) == 1
    assert limited_references[0] == references[0]

    calls = find_calls(target)
    assert [call.name for call in calls] == ["ABS", "SIN"]
    assert find_calls(target, "abs") == tuple(call for call in calls if call.name == "ABS")
    assert find_calls(target, "MissingFunc") == ()
    assert [call.name for call in find_calls(target, limit=1)] == ["ABS"]


def test_source_file_for_instance_uses_file_and_entry_fallbacks(tmp_path: Path) -> None:
    target = _target(tmp_path)
    instance = next(item for item in target.index.expanded_module_instances(target.target_name) if item.name == "Pump")

    missing_program = replace(instance, program="AbsentProgram", file="Fallback.x")
    assert _source_file_for_instance(target, missing_program) == "Fallback.x"

    no_file = replace(instance, program="AbsentProgram", file=None)
    assert _source_file_for_instance(target, no_file) == str(target.entry_file)

    no_source_path = SattLineProgram(name="Demo", code=target.base_picture, source_path=None)
    project = SattLineProject.from_programs({"Demo": no_source_path})
    target_without_source = replace(target, project=project)
    assert _source_file_for_instance(target_without_source, no_file) == str(target.entry_file)


def test_reference_picker_prefers_matching_text_then_falls_back(tmp_path: Path) -> None:
    target = _target(tmp_path)
    template = target.index.references_for(target.target_name)[0]
    first = replace(template, text="First")
    second = replace(template, text="Second")

    picker = _ReferencePicker((first, second))
    assert picker.take("Second") is second
    assert picker.take("First") is first

    fallback_picker = _ReferencePicker((first,))
    assert fallback_picker.take("Missing") is first
    assert fallback_picker.take("Missing") is None


def test_source_fields_maps_known_and_unknown_kinds() -> None:
    assert _source_fields("global", "GLOBAL SpeedRef", None) == ("SpeedRef", True, None)
    assert _source_fields("literal", None, 12.5) == (None, False, 12.5)
    assert _source_fields("variable", "SpeedRef", None) == ("SpeedRef", False, None)
    assert _source_fields(cast(MappingSourceKind, "unknown"), "RawValue", None) == ("RawValue", False, None)


def test_contract_directions_returns_no_contract_for_an_unknown_instance(tmp_path: Path) -> None:
    target = _target(tmp_path)
    instance = next(item for item in target.index.expanded_module_instances(target.target_name) if item.name == "Pump")
    unknown = replace(instance, path=("Demo", "MissingInstance"))

    assert _contract_directions(target, unknown) == (None, {})


def test_mapping_records_fallback_loop_without_a_contract(tmp_path: Path) -> None:
    target = _target(tmp_path)
    instance = next(item for item in target.index.expanded_module_instances(target.target_name) if item.name == "Pump")
    template_binding = instance.parameter_bindings[0]
    bindings = (
        replace(
            template_binding,
            formal_name="Speed",
            position=1,
            source_kind=ParserMappingSourceKind.VARIABLE,
            source_text="SpeedRef",
            literal_value=None,
            formal_datatype="real",
            source_datatype="real",
        ),
        replace(
            template_binding,
            formal_name="Speed",
            position=2,
            source_kind=ParserMappingSourceKind.LITERAL,
            source_text=None,
            literal_value=12.5,
            formal_datatype="real",
            source_datatype="real",
        ),
        replace(
            template_binding,
            formal_name="Speed",
            position=3,
            source_kind=ParserMappingSourceKind.GLOBAL,
            source_text="GLOBAL SpeedRef",
            literal_value=None,
            formal_datatype="real",
            source_datatype="real",
        ),
    )
    fallback_instance = replace(
        instance,
        path=("Demo", "MissingInstance"),
        name="MissingInstance",
        moduletype_name="MissingType",
        parameter_bindings=bindings,
    )

    records = _mapping_records_for_instance(
        target,
        fallback_instance,
        module_kind="moduletype_instance",
        source_file="Demo.x",
        mapping_references={},
    )

    assert [record.source_kind for record in records] == ["variable", "literal", "global"]
    assert [record.source for record in records] == ["SpeedRef", None, "SpeedRef"]
    assert [record.is_global for record in records] == [False, False, True]
    assert records[1].source_literal == 12.5
    assert records[1].source_datatype is None
    assert all(record.line is None and record.column is None for record in records)
    assert all(record.moduletype_name == "MissingType" for record in records)

    single_module_records = _mapping_records_for_instance(
        target,
        fallback_instance,
        module_kind="single_module",
        source_file="Demo.x",
        mapping_references={},
    )
    assert all(record.moduletype_name is None for record in single_module_records)


def test_cli_inspect_symbol_payload_covers_record_types_and_typedef_paths(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _write_project(tmp_path)

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "Demo.TypeDef:RecType")
    assert code == 0
    record = payload["records"][0]
    assert record["kind"] == "record"
    assert record["canonical_path"] == "Demo.TypeDef:RecType"
    assert record["initializer"] is None
    assert record["declaration_module_path"] == ["RecType"]

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "Demo.TypeDef:PumpType")
    assert code == 0
    assert payload["records"][0]["kind"] == "moduletype"

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "Running")
    assert code == 0
    running = payload["records"][0]
    assert running["kind"] == "local"
    assert running["initializer"] == "FALSE"
    assert running["declaration_module_path"] == ["PumpType"]

    code, payload = _inspect(capsys, project, "symbol", "--target", "Demo", "--name", "Flag")
    assert code == 0
    flag = payload["records"][0]
    assert flag["kind"] == "field"
    assert flag["initializer"] == "TRUE"
    assert flag["field_path"] == "Flag"


def test_cli_inspect_module_path_keeps_a_leading_typedef_segment(tmp_path: Path) -> None:
    target = _target(tmp_path)
    definition = next(
        item for item in target.index.definitions if item.kind is SymbolKind.DATATYPE and item.name == "RecType"
    )

    leading_default = replace(definition, module_path=("TypeDef:RecType", "Inner"))
    single_segment = replace(definition, module_path=("TypeDef:RecType",))
    assert _module_path(leading_default) == ("RecType", "Inner")
    assert _module_path(single_segment) == ("RecType",)
    assert _module_path(definition) == ("RecType",)


def test_cli_inspect_initializer_text_and_symbol_kinds() -> None:
    assert _initializer_text(None) is None
    assert _initializer_text(True) == "TRUE"
    assert _initializer_text(False) == "FALSE"
    assert _initializer_text(7) == "7"
    assert _initializer_text(2.5) == "2.5"
    assert _initializer_text("Label") == '"Label"'
    marker = object()
    assert _initializer_text(marker) == str(marker)

    assert _symbol_kind(SymbolKind.VARIABLE) == "local"
    assert _symbol_kind(SymbolKind.DATATYPE) == "record"
    assert _symbol_kind(SymbolKind.PARAMETER) == "parameter"
