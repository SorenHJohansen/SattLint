# pyright: reportPrivateUsage=false
"""Focused behavior tests for PictureDisplay runtime helper lookups."""

from __future__ import annotations

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
)

from sattlint.graphics.picture_display_runtime_helpers import (
    _candidate_moduletype_defs,
    _candidate_moduletype_index,
    _is_local_moduletype_def,
)
from sattlint.models.project_graph import ProjectGraph
from sattlint.utils.casefolding import unit_key

pytestmark = pytest.mark.unit


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _moduletype(
    name: str,
    *,
    library: str | None = None,
    file: str | None = None,
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=ModuleDef(),
        modulecode=None,
        origin_file=file,
        origin_lib=library,
    )


def test_moduletype_is_local_when_the_base_picture_has_no_origin() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
    )

    assert _is_local_moduletype_def(base_picture, _moduletype("Panel")) is True


def test_moduletype_library_matching_the_root_file_stem_decides_locality() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "Root"

    assert _is_local_moduletype_def(base_picture, _moduletype("Panel", library="Root", file="Other.s")) is True
    assert _is_local_moduletype_def(base_picture, _moduletype("Panel", library="Other", file="Root.s")) is False


def test_candidate_moduletype_defs_without_graph_definitions_returns_base_entries() -> None:
    base_definition = _moduletype("Panel", library="Lib", file="Root.s")
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[base_definition],
    )

    assert _candidate_moduletype_defs(base_picture, None) == (base_definition,)
    assert _candidate_moduletype_defs(base_picture, ProjectGraph()) == (base_definition,)


def test_candidate_moduletype_index_groups_definitions_by_folded_name() -> None:
    first_panel = _moduletype("Panel", library="Lib", file="A.s")
    second_panel = _moduletype("PANEL", library="Other", file="B.s")
    dial = _moduletype("Dial", library="Lib", file="C.s")
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[first_panel, second_panel],
    )
    graph = ProjectGraph(
        moduletype_defs={
            ("lib", "panel", "a.s"): first_panel,
            ("lib", "dial", "c.s"): dial,
        }
    )

    index = _candidate_moduletype_index(base_picture, graph)

    assert set(index) == {unit_key("Panel"), unit_key("Dial")}
    assert index[unit_key("Panel")] == (first_panel, second_panel)
    assert index[unit_key("Dial")] == (dial,)
