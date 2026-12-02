# pyright: reportPrivateUsage=false
"""Index reference and call-signature recording.

Covers skipped references (empty name, missing span, unresolved name), padded
definition keys for absolute module paths, frame modules with and without
frame-code recording, unknown calls, and builds that skip the reverse index.
"""

from __future__ import annotations

import pytest

from sattlint.core._semantic_index import SemanticIndexBuilder
from sattlint.parser_api import (
    BasePicture,
    DataType,
    Equation,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
    VarRef,
)
from sattlint.utils.casefolding import identifier_key


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _variable(name: str, datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> Variable:
    return Variable(name=name, datatype=datatype)


def _code(*calls: FuncCall) -> ModuleCode:
    return ModuleCode(
        equationblocks=[
            Equation(
                name="Main",
                position=(0.0, 0.0),
                size=(1.0, 1.0),
                code=[FuncCallStmt(call=call) for call in calls],
            )
        ]
    )


def _span(column: int) -> SourceSpan:
    return SourceSpan(column - 1, column, 3, column)


def _record_picture() -> BasePicture:
    return BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("Rec", "MyRecord"), _variable("Target")],
        datatype_defs=[
            DataType(
                name="MyRecord",
                description=None,
                datecode=None,
                var_list=[_variable("Alpha")],
                origin_file="Root.s",
                origin_lib="RootLib",
            )
        ],
        moduledef=ModuleDef(),
        modulecode=_code(
            FuncCall(name="ABS", args=(VarRef(name="Rec.Alpha", span=_span(1)),)),
            FuncCall(
                name="NoSuchBuiltin",
                args=(
                    VarRef(name="Missing", span=_span(9)),
                    VarRef(name="", span=_span(17)),
                    VarRef(name="Orphan"),
                ),
            ),
            FuncCall(name="ABS", args=(VarRef(name="Target", span=_span(25)),)),
        ),
    )


def test_unresolved_and_malformed_references_are_skipped() -> None:
    index = SemanticIndexBuilder(_record_picture()).build()
    occurrences = index.references_by_source[(identifier_key("RootLib"), identifier_key("Root.s"))]

    assert [occurrence.text for occurrence in occurrences] == ["Rec.Alpha", "Target"]
    field_occurrence = occurrences[0]
    assert field_occurrence.segment_texts == ("Rec", "Alpha")
    assert len(field_occurrence.definition_keys) == 2
    assert set(index.references_by_definition_key) == {
        (identifier_key("Root"), identifier_key("Rec")),
        (identifier_key("Root"), identifier_key("Rec"), identifier_key("Alpha")),
        (identifier_key("Root"), identifier_key("Target")),
    }
    # The unknown builtin carries no signature, so only the two known calls remain.
    assert [call.name for call in index.call_signatures] == ["ABS", "ABS"]
    assert [call.source_file for call in index.call_signatures] == ["Root.s", "Root.s"]


def _absolute_reference_picture() -> BasePicture:
    child = SingleModule(
        header=_header("Child"),
        modulecode=_code(FuncCall(name="ABS", args=(VarRef(name="Root.Parent.Param.Sub", span=_span(1)),))),
    )
    parent = SingleModule(
        header=_header("Parent"),
        localvariables=[_variable("Param")],
        submodules=[child],
    )
    return BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("RootLocal")],
        submodules=[parent],
    )


def test_absolute_module_path_references_pad_definition_keys() -> None:
    index = SemanticIndexBuilder(_absolute_reference_picture()).build()
    occurrences = index.references_by_source[(identifier_key("RootLib"), identifier_key("Root.s"))]

    assert [occurrence.text for occurrence in occurrences] == ["Root.Parent.Param.Sub"]
    definition_keys = occurrences[0].definition_keys
    param_key = (identifier_key("Root"), identifier_key("Parent"), identifier_key("Param"))
    sub_key = (*param_key, identifier_key("Sub"))
    # The written path has four segments but resolution yields one field segment,
    # so the last known key fills the remaining columns.
    assert definition_keys == (param_key, sub_key, sub_key, sub_key)
    assert set(index.references_by_definition_key) == {param_key, sub_key}


@pytest.mark.parametrize("build_reference_index", [True, False])
def test_reverse_reference_index_is_optional(build_reference_index: bool) -> None:
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("Target")],
        modulecode=_code(FuncCall(name="ABS", args=(VarRef(name="Target", span=_span(1)),))),
    )

    index = SemanticIndexBuilder(picture, build_reference_index=build_reference_index).build()

    file_key = (identifier_key("RootLib"), identifier_key("Root.s"))
    assert len(index.references_by_source[file_key]) == 1
    if build_reference_index:
        assert (identifier_key("Root"), identifier_key("Target")) in index.references_by_definition_key
    else:
        assert index.references_by_definition_key == {}


def _frame(*, name: str, variables: tuple[str, ...], references: tuple[str, ...]) -> FrameModule:
    return FrameModule(
        header=_header(name),
        moduleparameters=[_variable(variables[0])],
        localvariables=[_variable(variable) for variable in variables[1:]],
        submodules=[],
        moduledef=ModuleDef(),
        modulecode=_code(
            FuncCall(
                name="ABS", args=tuple(VarRef(name=ref, span=_span(index)) for index, ref in enumerate(references))
            )
        ),
    )


def test_frame_module_records_its_own_and_parent_references() -> None:
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("RootLocal")],
        submodules=[
            _frame(
                name="Frame",
                variables=("FrameParam", "FrameLocal"),
                references=("FrameLocal", "RootLocal"),
            )
        ],
    )

    index = SemanticIndexBuilder(picture).build()

    file_key = (identifier_key("RootLib"), identifier_key("Root.s"))
    assert [occurrence.text for occurrence in index.references_by_source[file_key]] == ["FrameLocal", "RootLocal"]
    paths = {definition.canonical_path for definition in index.definitions}
    assert {"Root.Frame.FrameParam", "Root.Frame.FrameLocal"} <= paths


def test_frame_code_inside_a_known_moduletype_keeps_only_frame_variables() -> None:
    frame = _frame(
        name="Frame",
        variables=("FrameParam", "FrameLocal"),
        references=("FrameLocal", "RootLocal"),
    )
    container = ModuleTypeDef(
        name="Container",
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("ContainerLocal")],
        submodules=[frame],
    )
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("RootLocal")],
        submodules=[ModuleTypeInstance(header=_header("Instance"), moduletype_name="Container")],
    )
    builder = SemanticIndexBuilder(picture)
    builder._moduletype_index = {identifier_key("Container"): [container]}
    builder._known_typedef_ids = {id(container)}
    root_context = builder.context_builder.build_for_basepicture()

    # A known module type has already recorded its own frame code, so the
    # instance walk keeps only references to the frame's own variables.
    builder._walk_submodules(
        picture.submodules or [],
        parent_context=root_context,
        module_path=("Root",),
        display_module_path=("Root",),
        current_origin_file="Root.s",
        current_origin_library="RootLib",
    )

    file_key = (identifier_key("RootLib"), identifier_key("Root.s"))
    assert [occurrence.text for occurrence in builder._references_by_source[file_key]] == ["FrameLocal"]
    paths = {definition.canonical_path for definition in builder._definitions_by_key.values()}
    assert "Root.Instance.Frame.FrameLocal" in paths


def test_reference_without_identifier_segments_is_skipped() -> None:
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("RootLocal")],
        moduleparameters=[_variable("")],
        modulecode=_code(
            FuncCall(name="ABS", args=(VarRef(name="RootLocal", span=_span(1)),)),
            FuncCall(name="ABS", args=(VarRef(name=".", span=_span(9)),)),
        ),
    )

    index = SemanticIndexBuilder(picture).build()

    file_key = (identifier_key("RootLib"), identifier_key("Root.s"))
    assert [occurrence.text for occurrence in index.references_by_source[file_key]] == ["RootLocal"]
