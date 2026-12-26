# pyright: reportPrivateUsage=false
"""Runtime-tree and placeholder correlation for local and dependency module types.

The cases pin which graphics objects anchor a PictureDisplay record, how a
local template maps back to its instance path, and how a module type that
cannot be resolved is kept out of the runtime tree.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    GraphObject,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)

from sattlint.graphics import picture_display_runtime_helpers as runtime_helpers_module
from sattlint.graphics.picture_display_paths import correlate_picture_display_records
from sattlint.graphics.picture_display_runtime import (
    build_runtime_tree,
    collect_concrete_composite_placeholders,
    correlate_composite_records,
    find_node,
)
from sattlint.graphics.picture_display_runtime_helpers import (
    _candidate_moduletype_defs,
    _file_stem_key,
    _is_local_moduletype_def,
)
from sattlint.graphics.validation import GraphicsCompositeRecord, PictureDisplayRecord
from sattlint.utils.casefolding import unit_key
from tests.helpers.parser_project_graph import project_graph_from_pictures


class _ObjectWithType:
    """A graphics object stub whose ``type`` value can be any object."""

    def __init__(self, type_value: object) -> None:
        self.type = type_value


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _module(name: str, submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None) -> SingleModule:
    return SingleModule(header=_header(name), moduledef=ModuleDef(), submodules=submodules or [])


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_header(name), moduletype_name=moduletype_name, parametermappings=[])


def _typed_object(type_value: object) -> GraphObject:
    return cast(GraphObject, _ObjectWithType(type_value))


def _moduletype(
    name: str,
    *,
    library: str | None = None,
    file: str | None = None,
    moduledef: ModuleDef | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        submodules=submodules or [],
        moduledef=moduledef,
        modulecode=None,
        origin_file=file,
        origin_lib=library,
    )


def _record(record_index: int) -> PictureDisplayRecord:
    return PictureDisplayRecord(
        record_index=record_index,
        record_start_line=record_index,
        record_end_line=record_index + 1,
    )


def _local_template_picture(graph_objects: list[GraphObject]) -> BasePicture:
    template = _moduletype("UdDisp", moduledef=ModuleDef(graph_objects=graph_objects))
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[template],
        submodules=[_instance("Instance", "UdDisp")],
    )
    base_picture.origin_file = "Root.s"
    return base_picture


def test_local_template_without_composite_objects_has_no_picture_display_anchor() -> None:
    base_picture = _local_template_picture(
        [_typed_object(7), _typed_object("TextObject")],
    )

    occurrences = correlate_picture_display_records(base_picture, (_record(1),))

    assert occurrences == ()


def test_local_template_composite_object_maps_the_record_to_the_instance_path() -> None:
    base_picture = _local_template_picture([GraphObject("CompositeObject")])

    (occurrence,) = correlate_picture_display_records(base_picture, (_record(1),))

    assert occurrence.program_name == "Root"
    assert occurrence.declaring_module_path == ("Root", "UdDisp")
    assert occurrence.resolution_module_path == ("Root", "Instance")
    assert occurrence.resolution_parent_step_adjustment == -1


def test_instances_nested_in_a_template_do_not_become_placeholders() -> None:
    template = _moduletype(
        "UdDisp",
        moduledef=ModuleDef(graph_objects=[GraphObject("CompositeObject")]),
        submodules=[
            _module("Wrapper", [_module("Inner"), _instance("NestedGraphics", "Missing")]),
            _instance("DirectGraphics", "Missing"),
        ],
    )
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[template],
        submodules=[_instance("Instance", "UdDisp"), _instance("MissingSlot", "NoSuchType")],
    )
    base_picture.origin_file = "Root.s"

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)
    occurrences = correlate_picture_display_records(base_picture, (_record(1), _record(2)))

    assert [placeholder.module_path for placeholder in placeholders] == [("Root", "UdDisp")]
    assert [occurrence.record.record_index for occurrence in occurrences] == [1]


def test_template_without_a_module_definition_has_no_placeholders() -> None:
    template = _moduletype("UdDisp")
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=None,
        moduletype_defs=[template],
        submodules=[_instance("Instance", "UdDisp")],
    )
    base_picture.origin_file = "Root.s"

    assert collect_concrete_composite_placeholders(base_picture, graph=None) == ()


def test_unresolved_instance_is_kept_out_of_the_runtime_tree() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        submodules=[_instance("MissingSlot", "NoSuchType")],
    )

    runtime_tree = build_runtime_tree(base_picture, graph=None)

    missing_slot = find_node(runtime_tree, ("Root", "MissingSlot"))
    assert missing_slot is not None
    assert missing_slot.children == ()
    assert missing_slot.resolved_moduletype_name is None


def test_ordered_moduletype_definitions_select_the_later_definition_for_the_instance() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[
            _moduletype("Dup", library="Lib", file="A.s"),
            _moduletype("Dup", library="Lib", file="B.s", submodules=[_module("Inner")]),
        ],
        submodules=[_instance("Slot", "Dup")],
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "Lib"

    runtime_tree = build_runtime_tree(base_picture, graph=None)

    slot = find_node(runtime_tree, ("Root", "Slot"))
    assert slot is not None
    assert slot.resolved_moduletype_name == "Dup"
    assert slot.current_file == "B.s"
    assert [child.name for child in slot.children] == ["Inner"]


def test_candidate_moduletype_defs_deduplicate_base_and_graph_entries() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[
            _moduletype("Dep", library="Lib", file="A.s"),
            _moduletype("Dep", library="Lib", file="A.s"),
        ],
    )
    graph = project_graph_from_pictures(
        {
            "DepA": BasePicture(
                header=_header("DepA"),
                name="DepA",
                moduletype_defs=[_moduletype("Dep", library="Lib", file="A.s")],
            ),
            "DepB": BasePicture(
                header=_header("DepB"),
                name="DepB",
                moduletype_defs=[_moduletype("Dep", library="Lib", file="B.s")],
            ),
        },
        source_paths={"DepA": Path("A.s"), "DepB": Path("B.s")},
        libraries={"DepA": "Lib", "DepB": "Lib"},
    )

    candidates = _candidate_moduletype_defs(base_picture, graph)

    assert [candidate.origin_file for candidate in candidates] == ["A.s", "B.s"]


def test_moduletype_without_an_origin_file_is_local_to_its_program() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
    )
    base_picture.origin_file = "Root.s"

    assert _is_local_moduletype_def(base_picture, _moduletype("Panel")) is True


def test_moduletype_from_another_program_is_not_local_when_the_program_file_is_unknown() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
    )
    base_picture.origin_lib = "Lib"

    assert _is_local_moduletype_def(base_picture, _moduletype("Dep", library="DepLib", file="Dep.s")) is False


def test_file_stem_key_falls_back_to_text_when_the_path_cannot_be_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ExplodingPath:
        def __init__(self, _value: object) -> None:
            raise TypeError("unparseable file name")

    monkeypatch.setattr(runtime_helpers_module, "Path", _ExplodingPath)

    assert _file_stem_key("RootLib.s") == unit_key("RootLib")


def test_both_correlations_accept_precomputed_placeholders() -> None:
    base_picture = _local_template_picture([GraphObject("CompositeObject")])
    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)
    picture_record = _record(1)
    composite_record = GraphicsCompositeRecord(
        record_index=1,
        record_start_line=1,
        record_end_line=2,
        family_code="5",
    )

    assert correlate_picture_display_records(
        base_picture,
        (picture_record,),
        placeholders=placeholders,
    ) == correlate_picture_display_records(base_picture, (picture_record,))
    assert correlate_composite_records(
        base_picture,
        (composite_record,),
        placeholders=placeholders,
    ) == correlate_composite_records(base_picture, (composite_record,))
    assert correlate_picture_display_records(base_picture, (picture_record,), placeholders=()) == ()
    assert correlate_composite_records(base_picture, (composite_record,), placeholders=()) == ()
