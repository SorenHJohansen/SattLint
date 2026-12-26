# pyright: reportPrivateUsage=false
"""Tests for the Change Review code model."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from sattline_parser.ast import (
    Assignment,
    BasePicture,
    DataType,
    Equation,
    IfStmt,
    MappingSource,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SourceSpan,
    Variable,
    VarRef,
)

from sattlint.change_review import _code_model as code_model_module
from sattlint.change_review._code_model import _iter_assignment_targets, _resolve_var_ref, build_code_model
from sattlint.change_review._project_view import ProjectVersionView
from sattlint.parser_api import parse_source_text


def _view(picture: BasePicture, tmp_path: Path, *, include_dependency_modules: bool = True) -> ProjectVersionView:
    return ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
        include_dependency_modules=include_dependency_modules,
    )


def test_record_fields_keep_only_target_declarations_but_index_dependency_provenance(tmp_path: Path) -> None:
    span = SourceSpan(start=10, end=16, line=2, column=1)
    picture = BasePicture(
        header=ModuleHeader(name="Demo", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        datatype_defs=[
            DataType(
                name="LocalRecord",
                description=None,
                datecode=1,
                origin_file="Demo.s",
                var_list=[Variable(name="LocalField", datatype="boolean")],
            ),
            DataType(
                name="SharedRecord",
                description=None,
                datecode=1,
                origin_file="Shared.s",
                origin_lib="Shared",
                var_list=[Variable(name="RemoteField", datatype="boolean", declaration_span=span)],
            ),
        ],
    )
    view = _view(picture, tmp_path)

    model = build_code_model(view, include_dependency_modules=False)

    assert [field.owner.field for field in model.declared_record_fields] == ["LocalField"]
    assert [owner.field for owner in model.record_fields.values()] == ["RemoteField"]


def test_assignment_targets_walk_nested_if_branches() -> None:
    statement = IfStmt(
        branches=(
            (
                VarRef(name="Cond"),
                (
                    Assignment(target=VarRef(name="A"), value=1),
                    Assignment(target=VarRef(name="B"), value=2),
                ),
            ),
            (
                VarRef(name="OtherCond"),
                (
                    IfStmt(
                        branches=(
                            (
                                VarRef(name="InnerCond"),
                                (Assignment(target=VarRef(name="C"), value=3),),
                            ),
                        ),
                        else_block=(Assignment(target=VarRef(name="D"), value=4),),
                    ),
                ),
            ),
        ),
        else_block=(Assignment(target=VarRef(name="E"), value=5),),
    )

    assert [target.name for target in _iter_assignment_targets(statement)] == ["A", "B", "C", "D", "E"]


def test_connection_only_instance_is_kept_when_typedef_is_unavailable(tmp_path: Path) -> None:
    header = ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))
    instance = ModuleTypeInstance(
        header=ModuleHeader(name="Valve", invoke_coord=(0.0, 0.0, 0.0, 0.5, 0.5)),
        moduletype_name="ExternalValveType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="Open"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="StartCmd"),
            )
        ],
    )
    base_picture = BasePicture(
        header=header,
        submodules=[instance],
        modulecode=None,
        moduledef=None,
    )
    view = _view(base_picture, tmp_path)

    model = build_code_model(view, include_dependency_modules=False)
    instance_model = next(module for module in model.modules if module.module_path == ("Root", "Valve"))

    assert instance_model.statements == ()
    assert [(connection.target, connection.source_name) for connection in instance_model.connections] == [
        ("Open", "StartCmd")
    ]


def test_casefold_colliding_moduletype_pair_is_not_cross_attributed(tmp_path: Path) -> None:
    lower = ModuleTypeDef(
        name="Straße",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    upper = ModuleTypeDef(
        name="STRASSE",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibB.s",
        origin_lib="LibB",
    )
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduletype_defs=[lower, upper],
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="AInst", invoke_coord=(0.0, 0.0, 0.0, 0.5, 0.5)),
                moduletype_name="Straße",
                parametermappings=[],
            ),
            ModuleTypeInstance(
                header=ModuleHeader(name="BInst", invoke_coord=(0.0, 0.0, 0.0, 0.5, 0.5)),
                moduletype_name="STRASSE",
                parametermappings=[],
            ),
        ],
        modulecode=None,
        moduledef=None,
    )
    view = _view(base_picture, tmp_path)

    model = build_code_model(view)
    by_path = {module.module_path: module for module in model.modules}

    assert (by_path[("Root", "AInst")].name, by_path[("Root", "AInst")].origin_library) == ("Straße", "LibA")
    assert (by_path[("Root", "BInst")].name, by_path[("Root", "BInst")].origin_library) == ("STRASSE", "LibB")


class _NamelessReference:
    def __init__(self, span: SourceSpan) -> None:
        self.name: object = None
        self.span = span


_BUILTIN_FIELD_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Tmr: Timer;
   Status: boolean := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Status = Tmr.Running;
ENDDEF (*BasePicture*);
"""


def test_builtin_record_field_reference_keeps_canonical_key_mapping(tmp_path: Path) -> None:
    view = _view(parse_source_text(_BUILTIN_FIELD_PROGRAM), tmp_path)
    reference = next(item for item in view.index.references_for("Demo") if item.text == "Tmr.Running")
    assert reference.target_key is not None
    assert reference.span is not None
    expected_key = ("TIMER", "RUNNING")
    assert view.canonical_key_for_parser_key(reference.target_key) == expected_key

    resolved = _resolve_var_ref(
        VarRef(name="Tmr.Running", span=reference.span),
        scope_keys={},
        view=view,
        source_file=reference.file,
        source_library=reference.library,
    )
    assert resolved == frozenset({expected_key})


def test_non_string_reference_name_falls_back_to_resolved_occurrences(tmp_path: Path) -> None:
    span = SourceSpan(start=10, end=14, line=3, column=5)
    assignment = Assignment(target=VarRef(name="Flow", span=span), value=1)
    picture = BasePicture(
        header=ModuleHeader(name="Demo", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        localvariables=[Variable(name="Flow", datatype="integer")],
        modulecode=ModuleCode(equationblocks=[Equation(name="Main", code=[assignment])]),
        moduledef=ModuleDef(),
    )
    view = _view(picture, tmp_path)
    reference = next(item for item in view.index.references if item.text == "Flow" and item.span == span)
    expected_key = view.canonical_key_for_parser_key(reference.target_key)
    assert expected_key is not None

    fallback = _resolve_var_ref(
        cast(VarRef, _NamelessReference(span)),
        scope_keys={"flow": ("DEMO", "FLOW")},
        view=view,
        source_file=reference.file,
        source_library=reference.library,
    )

    assert fallback == frozenset({expected_key})


_SEQUENCE_TYPEDEF_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   SeqType = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      State: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
      SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
         SEQINITSTEP Idle
            ENTERCODE
               State = 0;
         SEQTRANSITION Start WAIT_FOR True
         SEQSTEP Work
            ENTERCODE
               State = 1;
      ENDSEQUENCE
   ENDDEF (*SeqType*);

SUBMODULES
   First Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : SeqType;
   Second Invocation
      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5
       ) : SeqType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_sequence_facts_are_cached_per_typedef_node_and_attributed_to_each_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = parse_source_text(_SEQUENCE_TYPEDEF_SOURCE)
    view = _view(picture, tmp_path)
    structure_calls: list[int] = []
    step_calls: list[int] = []
    original_structure = code_model_module._collect_sequence_structure
    original_steps = code_model_module._collect_sequence_steps

    def _counting_structure(module_code: ModuleCode | None) -> dict[str, tuple[tuple[str, str | None], ...]]:
        structure_calls.append(id(module_code))
        return original_structure(module_code)

    def _counting_steps(module_code: ModuleCode | None) -> tuple[tuple[str, str], ...]:
        step_calls.append(id(module_code))
        return original_steps(module_code)

    monkeypatch.setattr(code_model_module, "_collect_sequence_structure", _counting_structure)
    monkeypatch.setattr(code_model_module, "_collect_sequence_steps", _counting_steps)

    model = build_code_model(view)
    first = model.modules_by_path[("Demo", "First")]
    second = model.modules_by_path[("Demo", "Second")]
    expected_structure = {
        "MainSeq": (
            ("step", "Idle"),
            ("transition", "Start"),
            ("step", "Work"),
        )
    }
    expected_steps = (("MainSeq", "Idle"), ("MainSeq", "Work"))

    assert first.sequence_structure == expected_structure
    assert second.sequence_structure == expected_structure
    assert first.sequence_steps == expected_steps
    assert second.sequence_steps == expected_steps
    assert [block.module_path for block in first.blocks] == [("Demo", "First")]
    assert [block.module_path for block in second.blocks] == [("Demo", "Second")]
    assert len(structure_calls) == 2
    assert len(step_calls) == 2
