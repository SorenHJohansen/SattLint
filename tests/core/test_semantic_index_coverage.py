# pyright: reportPrivateUsage=false
"""Semantic-index construction behavior.

Covers record-leaf definitions, cycle and unknown-type expansion stops,
initializer/modifier serialization, graphics bindings without values, global
lookup, and the root-only dependency filter.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.core._semantic_index import SemanticIndexBuilder
from sattlint.core.semantic import build_snapshot_from_loaded_project
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    DataType,
    GraphicsBinding,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SourceSpan,
    Variable,
    VarRef,
)
from tests.helpers.graphics_attachments_support import graph_with_attachments, graphics_attachments


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _variable(name: str, datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> Variable:
    return Variable(name=name, datatype=datatype)


def _datatype(name: str, fields: list[Variable], *, library: str) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=fields,
        origin_file=f"{library}.s",
        origin_lib=library,
    )


def _record_picture() -> BasePicture:
    return BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("Rec", "MyRecord")],
        datatype_defs=[
            _datatype(
                "MyRecord",
                [_variable("Alpha"), _variable("Nested", "InnerRecord")],
                library="RootLib",
            ),
            _datatype("InnerRecord", [_variable("Leaf", ScalarDatatype.BOOLEAN)], library="RootLib"),
        ],
    )


def test_record_variables_contribute_nested_field_definitions() -> None:
    builder = SemanticIndexBuilder(_record_picture(), root_origin_library="RootLib")

    definitions = {definition.canonical_path: definition for definition in builder.build().definitions}

    root = definitions["Root.Rec"]
    assert root.field_path is None
    assert root.kind == "local"
    field = definitions["Root.Rec.Alpha"]
    assert (field.kind, field.datatype, field.field_path) == ("field", "integer", "Alpha")
    assert (field.source_file, field.source_library) == ("RootLib.s", "RootLib")
    nested = definitions["Root.Rec.Nested.Leaf"]
    assert (nested.datatype, nested.field_path) == ("boolean", "Nested.Leaf")
    assert nested.declaration_span is None


def test_record_expansion_stops_at_cycles_and_unknown_types() -> None:
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("Rec", "Node")],
        datatype_defs=[
            _datatype(
                "Node",
                [_variable("Self", "Node"), _variable("Missing", "NoSuchRecord"), _variable("Value")],
                library="RootLib",
            )
        ],
    )

    definitions = {definition.canonical_path for definition in SemanticIndexBuilder(picture).build().definitions}

    assert "Root.Rec.Self" in definitions
    assert "Root.Rec.Missing" in definitions
    assert "Root.Rec.Value" in definitions
    assert "Root.Rec.Self.Self" not in definitions


def test_scalar_root_and_unknown_field_have_no_field_definition() -> None:
    builder = SemanticIndexBuilder(_record_picture(), root_origin_library="RootLib")

    assert builder._lookup_field_definition(ScalarDatatype.INTEGER, ("Alpha",)) is None
    assert builder._lookup_field_definition("MyRecord", ("Missing",), library="RootLib") is None


def test_graphics_binding_without_a_value_is_ignored(tmp_path: Path) -> None:
    base_picture = BasePicture(
        header=_header("Demo"),
        name="Demo",
        localvariables=[_variable("Flow")],
        origin_file="Demo.s",
        origin_lib="DemoLib",
    )
    span = SourceSpan(0, 4, 2, 1)
    bindings = (
        GraphicsBinding(kind="literal", raw_text="", value=None, span=span),
        GraphicsBinding(kind="var", raw_text="Flow", value=VarRef(name="Flow", span=span), span=span),
    )
    graph = graph_with_attachments(base_picture, graphics_attachments(file_name="Demo.g", bindings=bindings))

    snapshot = build_snapshot_from_loaded_project(
        base_picture,
        graph,
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
    )

    assert [(reference.line, reference.text) for reference in snapshot.find_references_to("Flow")] == [(2, "Flow")]


def test_global_lookup_is_case_insensitive_and_ignores_empty_names() -> None:
    picture = BasePicture(
        header=_header("Root"),
        moduleparameters=[_variable("Input")],
    )
    builder = SemanticIndexBuilder(picture)

    assert builder._lookup_global_variable(None) is None
    assert builder._lookup_global_variable("") is None
    assert builder._lookup_global_variable("missing") is None
    resolved = builder._lookup_global_variable("INPUT")
    assert resolved is not None
    assert resolved.name == "Input"


def test_variable_modifiers_collect_every_flag_in_a_stable_order() -> None:
    picture = BasePicture(
        header=_header("Root"),
        localvariables=[
            Variable(name="Const", datatype=ScalarDatatype.INTEGER, const=True),
            Variable(name="State", datatype=ScalarDatatype.INTEGER, state=True),
            Variable(name="OpSave", datatype=ScalarDatatype.INTEGER, opsave=True),
            Variable(name="Secure", datatype=ScalarDatatype.INTEGER, secure=True),
            Variable(name="Global", datatype=ScalarDatatype.INTEGER, global_var=True),
            _variable("Plain"),
        ],
    )

    modifiers = {
        definition.canonical_path: definition.modifiers
        for definition in SemanticIndexBuilder(picture).build().definitions
    }

    assert modifiers == {
        "Root.Const": ("const",),
        "Root.State": ("state",),
        "Root.OpSave": ("opsave",),
        "Root.Secure": ("secure",),
        "Root.Global": ("global",),
        "Root.Plain": (),
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, "TRUE"),
        (False, "FALSE"),
        (7, "7"),
        (2.5, "2.5"),
        ("abc", '"abc"'),
        ({"b": 1, "a": 2}, '{"a": 2, "b": 1}'),
        ({1: "x"}, '{"1": "x"}'),
        ((1, 2), "(1, 2)"),
    ],
)
def test_initializer_text_serializes_each_value_shape(value: object, expected: str | None) -> None:
    assert SemanticIndexBuilder._initializer_text(value) == expected


def test_dependency_module_types_are_skipped_for_root_only_builds() -> None:
    root_type = ModuleTypeDef(
        name="LocalType",
        origin_file="Root.s",
        origin_lib="RootLib",
        localvariables=[_variable("LocalVal")],
    )
    dependency_type = ModuleTypeDef(
        name="DepType",
        origin_file="Dep.s",
        origin_lib="DepLib",
        localvariables=[_variable("DepVal")],
    )
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[root_type, dependency_type],
        submodules=[
            ModuleTypeInstance(header=_header("LocalInst"), moduletype_name="LocalType"),
            ModuleTypeInstance(header=_header("DepInst"), moduletype_name="DepType"),
            ModuleTypeInstance(header=_header("Unresolved"), moduletype_name="NoSuchType"),
        ],
    )
    builder = SemanticIndexBuilder(
        picture,
        root_origin_file="Root.s",
        root_origin_library="RootLib",
        include_dependency_modules=False,
    )

    paths = {definition.canonical_path for definition in builder.build().definitions}

    assert "Root.LocalInst.LocalVal" in paths
    assert "LocalType.LocalVal" in paths
    assert not any(path.startswith("Root.DepInst") for path in paths)
    assert not any(path.startswith("DepType.") for path in paths)
    assert not any(path.startswith("Root.Unresolved") for path in paths)


def test_project_graph_targets_keep_dependency_modules_by_default() -> None:
    dependency_type = ModuleTypeDef(
        name="DepType",
        origin_file="Dep.s",
        origin_lib="DepLib",
        localvariables=[_variable("DepVal")],
    )
    picture = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[dependency_type],
        submodules=[ModuleTypeInstance(header=_header("DepInst"), moduletype_name="DepType")],
    )

    snapshot = build_snapshot_from_loaded_project(
        picture,
        ProjectGraph(),
        entry_file=Path("Root.s"),
        workspace_root=Path(),
    )

    assert "Root.DepInst.DepVal" in {definition.canonical_path for definition in snapshot.definitions}
