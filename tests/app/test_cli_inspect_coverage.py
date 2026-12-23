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
    _normalized_module_path,
    _ReferencePicker,
    _source_fields,
    _source_file_for_instance,
    collect_inspect_facts,
    collect_mapping_records,
    collect_module_records,
    definition_canonical_path,
    find_calls,
    find_definitions,
    find_references,
    load_inspect_target,
)
from sattlint.cli._inspect import _initializer_text, _matches_any, _module_path, _symbol_kind
from sattlint.cli._project import apply_target_filter, effective_project_config, resolve_project_file
from sattlint.cli.entry import run_cli
from sattlint.config.types import ConfigDict
from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    LoadValidation,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
    parse_source_text,
)
from sattlint.parser_api import MappingSourceKind as ParserMappingSourceKind
from sattlint.project.parser_adapter import (
    ParserProjectBinding,
    load_parser_project_batch,
    load_parser_projects,
)
from sattlint.utils.casefolding import identifier_key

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
    assert find_references(target, status, limit=0) == ()

    calls = find_calls(target)
    assert [call.name for call in calls] == ["ABS", "SIN"]
    assert find_calls(target, "abs") == tuple(call for call in calls if call.name == "ABS")
    assert find_calls(target, "MissingFunc") == ()
    assert [call.name for call in find_calls(target, limit=1)] == ["ABS"]
    assert find_calls(target, limit=0) == ()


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


def test_mapping_records_require_a_lexical_scope(tmp_path: Path) -> None:
    target = _target(tmp_path)
    instance = next(item for item in target.index.expanded_module_instances(target.target_name) if item.name == "Pump")
    unknown = replace(instance, path=("Demo", "MissingInstance"))

    with pytest.raises(RuntimeError, match="has no lexical mapping scope"):
        inspect_module._InspectIndex(target).mapping_records_for_instance(
            unknown,
            module_kind="moduletype_instance",
            source_file="Demo.x",
        )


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


def test_module_matching_without_patterns_accepts_every_path() -> None:
    assert _matches_any(("Demo", "Panel"), ()) is True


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


def _many_instance_source(count: int) -> str:
    instances = "\n".join(
        f"""   Pump{index} Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => SpeedRef);"""
        for index in range(count)
    )
    return f"""\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Many"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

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

SUBMODULES
{instances}

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
ENDDEF (*BasePicture*);
"""


def _target_from_source(tmp_path: Path, source: str, name: str = "Many") -> InspectTarget:
    programs = tmp_path / "programs"
    programs.mkdir(exist_ok=True)
    source_path = programs / f"{name}.x"
    source_path.write_text(source, encoding="utf-8")
    picture = parse_source_text(source)
    program = SattLineProgram(name=name, code=picture, source_path=source_path)
    project = SattLineProject.from_programs({name: program})
    return InspectTarget(
        target_name=name,
        base_picture=picture,
        graph=ProjectGraph(),
        entry_file=source_path,
        workspace_root=tmp_path,
        project=project,
    )


def test_many_instances_share_one_direction_and_access_computation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = _target_from_source(tmp_path, _many_instance_source(40))
    references_calls: list[str | None] = []
    definitions_calls: list[str | None] = []
    original_references_for = type(target.index).references_for
    original_definitions_for = type(target.index).definitions_for

    def spy_references_for(self: object, unit: str | None = None) -> object:
        references_calls.append(unit)
        return original_references_for(self, unit)  # type: ignore[arg-type]

    def spy_definitions_for(self: object, unit: str | None = None) -> object:
        definitions_calls.append(unit)
        return original_definitions_for(self, unit)  # type: ignore[arg-type]

    access_calls: list[str] = []
    original_access_data = inspect_module._InspectIndex._owner_access_data

    def spy_access_data(self: object, owner: str) -> object:
        access_calls.append(owner)
        return original_access_data(self, owner)  # type: ignore[arg-type]

    def fail_contract(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("inspect must not build one contract per instance")

    monkeypatch.setattr(type(target.index), "references_for", spy_references_for)
    monkeypatch.setattr(type(target.index), "definitions_for", spy_definitions_for)
    monkeypatch.setattr(inspect_module._InspectIndex, "_owner_access_data", spy_access_data)
    monkeypatch.setattr(inspect_module, "module_contract", fail_contract, raising=False)

    facts = collect_inspect_facts(target)

    assert len(facts.modules) == 40
    assert len(facts.mappings) == 40
    assert [record.instance_name for record in facts.modules] == [f"Pump{index}" for index in range(40)]
    assert all(record.target_direction == "input" for record in facts.mappings)
    assert len(references_calls) <= 2
    assert {str(unit).casefold() for unit in references_calls} == {"many"}
    assert definitions_calls == []
    assert len(access_calls) <= 1


def test_inspect_module_filter_and_limit_skip_unmatched_record_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = _target_from_source(tmp_path, _many_instance_source(5))
    calls: list[tuple[str, ...]] = []
    original = inspect_module._InspectIndex.mapping_records_for_instance

    def spy_mapping_records(
        self: object,
        instance: object,
        **kwargs: object,
    ) -> object:
        calls.append(tuple(instance.path))  # type: ignore[attr-defined]
        return original(self, instance, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(inspect_module._InspectIndex, "mapping_records_for_instance", spy_mapping_records)

    modules = collect_module_records(
        target,
        module_filter=lambda path: path[-1] == "Pump2",
        limit=1,
    )
    assert [record.instance_name for record in modules] == ["Pump2"]
    assert calls == [("Many", "Pump2")]

    calls.clear()
    mappings = collect_mapping_records(
        target,
        module_filter=lambda path: path[-1] in {"Pump2", "Pump3"},
        limit=1,
    )
    assert [record.instance_name for record in mappings] == ["Pump2"]
    assert calls == [("Many", "Pump2")]

    calls.clear()
    assert collect_module_records(target, limit=0) == ()
    assert collect_mapping_records(target, limit=0) == ()
    assert calls == []


def test_load_inspect_target_honors_disabled_companion_loading_for_batch_path(
    tmp_path: Path,
) -> None:
    project_path = _write_project(tmp_path)
    programs = tmp_path / "programs"
    (programs / "Demo.y").write_text("not a graphics record\n", encoding="utf-8")
    (programs / "Demo.q").write_text("", encoding="utf-8")
    (programs / "Consumer.x").write_text(
        _PROGRAM.replace("name: Demo", "name: Consumer"),
        encoding="utf-8",
    )
    (programs / "Consumer.z").write_text("Demo\n", encoding="utf-8")
    resolved = resolve_project_file(str(project_path))
    cfg = apply_target_filter(effective_project_config(resolved, quiet=True), ("Demo",))

    target = load_inspect_target(cfg, "Demo")

    loaded = {program.name: program for program in target.project.programs().values()}
    assert "Demo" in loaded
    assert target.graph.program_for("Consumer") is not None
    assert all(program.graphics is None for program in loaded.values())
    assert all(getattr(program, "distribution", None) is None for program in loaded.values())


def _load_binding(
    program_dir: Path,
    *,
    load_graphics: bool,
    load_distribution: bool,
) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
    )


def _minimal_program_source(name: str) -> str:
    return f"""\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Value: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
ENDDEF (*BasePicture*);
"""


def test_parser_batch_load_honors_companion_options(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Demo.s").write_text(_minimal_program_source("Demo"), encoding="utf-8")
    (program_dir / "Demo.g").write_text("", encoding="utf-8")
    (program_dir / "Demo.p").write_text("", encoding="utf-8")
    (program_dir / "Consumer.s").write_text(_minimal_program_source("Consumer"), encoding="utf-8")
    (program_dir / "Consumer.l").write_text("Demo\n", encoding="utf-8")

    disabled = _load_binding(program_dir, load_graphics=False, load_distribution=False)
    results = load_parser_projects(disabled, ["Demo", "Consumer"])
    assert results["Demo"].ok and results["Consumer"].ok
    demo = results["Demo"].project.get("Demo") if results["Demo"].project is not None else None
    assert demo is not None
    assert demo.graphics is None
    assert demo.distribution is None

    batch = load_parser_project_batch(
        _load_binding(program_dir, load_graphics=False, load_distribution=False),
        "Demo",
        ("Consumer",),
    )
    assert batch.target_error is None
    assert batch.target_project is not None
    assert batch.target_project.get("Demo").graphics is None
    assert [result.ok for _name, result in batch.consumer_results] == [True]

    graphics_only = load_parser_projects(
        _load_binding(program_dir, load_graphics=True, load_distribution=False),
        ["Demo"],
    )
    assert graphics_only["Demo"].ok
    assert graphics_only["Demo"].project is not None
    loaded_demo = graphics_only["Demo"].project.get("Demo")
    assert loaded_demo is not None
    assert loaded_demo.graphics is not None
    assert loaded_demo.distribution is None

    companions_enabled = load_parser_projects(
        _load_binding(program_dir, load_graphics=True, load_distribution=True),
        ["Demo"],
    )
    assert not companions_enabled["Demo"].ok


_NESTED_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Nested"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LeafType = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      LeafParam: real;
   LOCALVARIABLES
      LeafLocal: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK LeafEq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      LeafLocal = LeafParam;
   ENDDEF (*LeafType*);

   OuterType = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      OuterParam: real;
   LOCALVARIABLES
      OuterLocal: real := 1.0;
   SUBMODULES
      NestedLeaf Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : LeafType (
         LeafParam => OuterParam);
      NestedPlain Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MODULEDEFINITION DateCode_ 4
      MODULEPARAMETERS
         PlainParam: real;
      LOCALVARIABLES
         PlainLocal: real := 0.0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK PlainEq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
         PlainLocal = PlainParam;
      ENDDEF (*NestedPlain*) (PlainParam => OuterParam);
      NestedFrame Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MODULEDEFINITION DateCode_ 5 ( Frame_Module )
      MODULEPARAMETERS
         FrameParam: real;
      LOCALVARIABLES
         FrameLocal: real := 0.0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK FrameEq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
         FrameLocal = FrameParam;
      ENDDEF (*NestedFrame*) (FrameParam => OuterParam);
      NestedGhost Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MissingNestedType (
         GhostParam => OuterParam);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*OuterType*);

LOCALVARIABLES
   RootValue: real := 5.0;

SUBMODULES
   Outer Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : OuterType (
      OuterParam => RootValue,
      OuterParam => 3.5,
      OuterParam => GLOBAL RootValue,
      ExtraParam => MissingValue);
   Broken Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : LeafType (
      LeafParam => MissingSource);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
ENDDEF (*BasePicture*);
"""


_DEPENDENCY_LIBRARY_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Lib"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   DepInner = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      InnerParam: real;
   LOCALVARIABLES
      InnerLocal: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK InnerEq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      InnerLocal = InnerParam;
   ENDDEF (*DepInner*);

   DepOuter = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      OuterParam: real;
   LOCALVARIABLES
      OuterLocal: real := 1.0;
   SUBMODULES
      DepInnerInstance Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : DepInner (
         InnerParam => OuterParam);
      DepPlain Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MODULEDEFINITION DateCode_ 4
      MODULEPARAMETERS
         PlainParam: real;
      LOCALVARIABLES
         PlainLocal: real := 0.0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK PlainEq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
         PlainLocal = PlainParam;
      ENDDEF (*DepPlain*) (PlainParam => OuterParam);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*DepOuter*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
ENDDEF (*BasePicture*);
"""


_DEPENDENCY_ROOT_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   RootValue: real := 5.0;

SUBMODULES
   DepInstance Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : DepOuter (
      OuterParam => RootValue);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
ENDDEF (*BasePicture*);
"""


def test_nested_module_instances_and_mapping_rows(tmp_path: Path) -> None:
    target = _target_from_source(tmp_path, _NESTED_SOURCE, name="Nested")

    facts = collect_inspect_facts(target)
    modules = {record.module_path: record for record in facts.modules}

    assert set(modules) == {
        ("Nested", "Outer"),
        ("Nested", "Outer", "NestedLeaf"),
        ("Nested", "Outer", "NestedPlain"),
        ("Nested", "Outer", "NestedFrame"),
        ("Nested", "Outer", "NestedGhost"),
        ("Nested", "Broken"),
    }
    outer = modules[("Nested", "Outer")]
    assert outer.kind == "moduletype_instance"
    assert outer.moduletype_name == "OuterType"
    assert outer.moduletype_origin_file == "Nested.x"
    nested_leaf = modules[("Nested", "Outer", "NestedLeaf")]
    assert nested_leaf.kind == "moduletype_instance"
    assert nested_leaf.moduletype_origin_file == "Nested.x"
    nested_plain = modules[("Nested", "Outer", "NestedPlain")]
    assert nested_plain.kind == "single_module"
    assert nested_plain.moduletype_origin_file is None
    nested_frame = modules[("Nested", "Outer", "NestedFrame")]
    assert nested_frame.kind == "frame_module"
    nested_ghost = modules[("Nested", "Outer", "NestedGhost")]
    assert nested_ghost.kind == "moduletype_instance"
    assert nested_ghost.moduletype_name == "MissingNestedType"
    assert nested_ghost.moduletype_origin_file is None

    rows = [
        (
            record.module_path,
            record.target,
            record.source_kind,
            record.source,
            record.source_literal,
            record.is_global,
            record.target_direction,
            record.source_datatype,
        )
        for record in facts.mappings
    ]
    assert rows == [
        (("Nested", "Outer"), "OuterParam", "variable", "RootValue", None, False, "input", "real"),
        (("Nested", "Outer"), "OuterParam", "literal", None, 3.5, False, "input", None),
        (("Nested", "Outer"), "OuterParam", "global", "RootValue", None, True, "input", None),
        (("Nested", "Outer"), "ExtraParam", "variable", "MissingValue", None, False, "unknown", None),
        (("Nested", "Outer", "NestedLeaf"), "LeafParam", "variable", "OuterParam", None, False, "input", "real"),
        (("Nested", "Outer", "NestedPlain"), "PlainParam", "variable", "OuterParam", None, False, "input", "real"),
        (("Nested", "Outer", "NestedFrame"), "FrameParam", "variable", "OuterParam", None, False, "unknown", "real"),
        (("Nested", "Outer", "NestedGhost"), "GhostParam", "variable", "OuterParam", None, False, "unknown", None),
        (("Nested", "Broken"), "LeafParam", "variable", "MissingSource", None, False, "input", None),
    ]


def test_nested_dependency_moduletype_contexts_and_mapping_rows(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    root_path = programs / "Demo.x"
    library_path = programs / "Lib.s"
    root_source = _DEPENDENCY_ROOT_SOURCE
    library_source = _DEPENDENCY_LIBRARY_SOURCE
    root_path.write_text(root_source, encoding="utf-8")
    library_path.write_text(library_source, encoding="utf-8")
    root_picture = parse_source_text(root_source)
    library_picture = parse_source_text(library_source)
    project = SattLineProject.from_programs(
        {
            "Demo": SattLineProgram(
                name="Demo",
                code=root_picture,
                dependencies=("Lib",),
                source_path=root_path,
            ),
            "Lib": SattLineProgram(
                name="Lib",
                code=library_picture,
                source_path=library_path,
                library="LibK",
            ),
        }
    )
    target = InspectTarget(
        target_name="Demo",
        base_picture=root_picture,
        graph=ProjectGraph(),
        entry_file=root_path,
        workspace_root=tmp_path,
        project=project,
    )

    facts = collect_inspect_facts(target)
    modules = {record.module_path: record for record in facts.modules}
    dep_outer = modules[("Demo", "DepInstance")]
    assert dep_outer.kind == "moduletype_instance"
    assert dep_outer.moduletype_name == "DepOuter"
    assert dep_outer.moduletype_origin_file == "Lib.s"
    assert dep_outer.moduletype_origin_library == "LibK"
    assert dep_outer.source_file == str(root_path)
    dep_inner = modules[("Demo", "DepInstance", "DepInnerInstance")]
    assert dep_inner.kind == "moduletype_instance"
    assert dep_inner.moduletype_name == "DepInner"
    assert dep_inner.moduletype_origin_file == "Lib.s"
    assert dep_inner.moduletype_origin_library == "LibK"
    dep_plain = modules[("Demo", "DepInstance", "DepPlain")]
    assert dep_plain.kind == "single_module"
    assert dep_plain.moduletype_origin_file is None

    rows = [
        (
            record.module_path,
            record.target,
            record.source_kind,
            record.source,
            record.target_direction,
            record.source_datatype,
        )
        for record in facts.mappings
    ]
    assert rows == [
        (("Demo", "DepInstance"), "OuterParam", "variable", "RootValue", "input", "real"),
        (("Demo", "DepInstance", "DepInnerInstance"), "InnerParam", "variable", "OuterParam", "input", "real"),
        (("Demo", "DepInstance", "DepPlain"), "PlainParam", "variable", "OuterParam", "input", "real"),
    ]


def test_mapping_source_text_covers_literal_and_empty_source_paths(tmp_path: Path) -> None:
    target = _target_from_source(tmp_path, _NESTED_SOURCE, name="Nested")
    scope = target.index.scope_graph("Nested").scope_at(("Nested", "Outer")).scope
    assert scope is not None
    mapping = next(iter(scope.mappings))

    assert (
        inspect_module._mapping_source_text(
            replace(mapping, source_kind=ParserMappingSourceKind.LITERAL, source_literal=None)
        )
        is None
    )
    assert (
        inspect_module._mapping_source_text(
            replace(mapping, source_kind=ParserMappingSourceKind.LITERAL, source_literal=2.5)
        )
        == "2.5"
    )
    assert inspect_module._mapping_source_text(replace(mapping, source_path=())) is None
    assert (
        inspect_module._mapping_source_text(
            replace(mapping, source_kind=ParserMappingSourceKind.GLOBAL, source_path=("A", "B"))
        )
        == "GLOBAL A.B"
    )
    assert inspect_module._mapping_source_text(replace(mapping, source_path=("A", "B"))) == "A.B"


def test_moduletype_origin_and_context_fail_loudly_on_inconsistent_index(tmp_path: Path) -> None:
    target = _target_from_source(tmp_path, _NESTED_SOURCE, name="Nested")
    index = inspect_module._InspectIndex(target)
    instances = {
        tuple(instance.path): instance for instance in target.index.expanded_module_instances(target.target_name)
    }
    outer = instances[("Nested", "Outer")]
    nested_leaf = instances[("Nested", "Outer", "NestedLeaf")]

    with pytest.raises(
        RuntimeError,
        match=r"module-type instance 'Nested\.Outer' references missing definition 'MissingKey'",
    ):
        index.moduletype_origin(replace(outer, moduletype_key="MissingKey"))

    with pytest.raises(
        RuntimeError,
        match=r"module-type instance 'Nested\.Outer' references missing definition 'MissingKey'",
    ):
        index._context_for(replace(outer, moduletype_key="MissingKey"))

    index._instances_by_path[("Nested", "Outer")] = replace(outer, moduletype_key=None)
    with pytest.raises(
        RuntimeError,
        match=r"enclosing module-type instance 'Nested\.Outer' has no module-type definition key",
    ):
        index._context_for(nested_leaf)

    index._instances_by_path[("Nested", "Outer")] = replace(outer, moduletype_key="MissingKey")
    with pytest.raises(
        RuntimeError,
        match=r"enclosing module-type instance 'Nested\.Outer' references missing definition 'MissingKey'",
    ):
        index._context_for(nested_leaf)

    index._instances_by_path[("Nested", "Outer")] = outer
    missing_child = replace(nested_leaf, path=("Nested", "Outer", "MissingChild"))
    with pytest.raises(
        RuntimeError,
        match="has no declaration scope under module type 'OuterType'",
    ):
        index._context_for(missing_child)


def _reference_find_definitions(
    target: InspectTarget,
    query: str,
    *,
    limit: int | None = None,
) -> tuple[object, ...]:
    raw = query.strip()
    if not raw:
        return ()
    segments = tuple(segment for segment in raw.split(".") if segment)
    if not segments:
        return ()
    key = tuple(identifier_key(segment) for segment in segments)
    definitions = target.index.definitions
    folded_paths = {
        tuple(identifier_key(segment) for segment in definition_canonical_path(definition).split(".")): definition
        for definition in definitions
    }
    direct = folded_paths.get(key)
    if direct is not None:
        return (direct,)
    matches: list[tuple[int, int, str, object]] = []
    for definition in definitions:
        canonical = definition_canonical_path(definition)
        definition_key = tuple(identifier_key(segment) for segment in canonical.split("."))
        if definition_key[-len(key) :] == key:
            matches.append((len(key), len(definition_key), canonical.casefold(), definition))
    matches.sort(key=lambda item: (-item[0], item[1], item[2]))
    results = tuple(item[3] for item in matches)
    return results if limit is None else results[:limit]


def test_find_definitions_parity_and_query_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _target(tmp_path)
    queries = ("Status", "RecType.Flag", "RecType", "Flag", "BasePicture.Status", "Missing", "   ", "...")
    for query in queries:
        assert find_definitions(target, query) == _reference_find_definitions(target, query), query
        assert find_definitions(target, query, limit=1) == _reference_find_definitions(target, query, limit=1), query

    seen_queries: list[str] = []
    index_type = type(target.index)
    real_suffix = index_type.definitions_by_suffix

    def spy_suffix(self: object, suffix: str, **kwargs: object) -> object:
        seen_queries.append(suffix)
        return real_suffix(self, suffix, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(index_type, "definitions_by_suffix", spy_suffix)
    assert find_definitions(target, "Status")
    assert seen_queries == ["Status"]


def test_find_calls_parity_and_query_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _target(tmp_path)

    def reference_calls(query: str = "", limit: int | None = None) -> tuple[object, ...]:
        needle = identifier_key(query.strip()) if query.strip() else ""
        found = [
            call
            for call in target.index.calls
            if call.signature is not None and (not needle or identifier_key(call.name) == needle)
        ]
        return tuple(found if limit is None else found[:limit])

    for query in ("", "ABS", "abs", "SIN", "MissingFunc"):
        assert find_calls(target, query) == reference_calls(query), query
        assert find_calls(target, query, limit=1) == reference_calls(query, limit=1), query

    seen_names: list[str] = []
    index_type = type(target.index)
    real_by_name = index_type.calls_by_name

    def spy_by_name(self: object, name: str, **kwargs: object) -> object:
        seen_names.append(name)
        return real_by_name(self, name, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(index_type, "calls_by_name", spy_by_name)
    assert find_calls(target, "ABS")
    assert seen_names == ["ABS"]


def test_load_inspect_target_uses_read_only_parser_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = parse_source_text(_PROGRAM)
    source_path = tmp_path / "Demo.x"
    project = SattLineProject.from_programs(
        {"Demo": SattLineProgram(name="Demo", code=picture, source_path=source_path)}
    )
    captured: dict[str, object] = {}

    def fake_load_project(
        cfg: ConfigDict,
        target_name: str | None = None,
        **kwargs: object,
    ) -> tuple[BasePicture, ProjectGraph]:
        del cfg
        captured["target_name"] = target_name
        captured.update(kwargs)
        return picture, ProjectGraph(project=project)

    monkeypatch.setattr(inspect_module, "load_project", fake_load_project)

    target = load_inspect_target(cast(ConfigDict, {"program_dir": str(tmp_path)}), "Demo")

    assert captured["target_name"] == "Demo"
    assert captured["load_graphics"] is False
    assert captured["load_distribution"] is False
    assert captured["validate"] is LoadValidation.NONE
    assert captured["status_update_fn"] is None
    assert captured["live_status"] is False
    assert target.project is project
