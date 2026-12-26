"""Project graph graphics attachment lookup for unindexed pictures."""

from __future__ import annotations

from sattline_parser.models.ast_model import BasePicture, ModuleDef, ModuleHeader

from sattlint.models.program_identity import program_identity
from sattlint.models.project_graph import (
    EMPTY_GRAPHICS_ATTACHMENTS,
    GraphicsAttachments,
    ProjectGraph,
)
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def test_graphics_attachments_for_an_unindexed_picture_uses_the_program_identity() -> None:
    picture = BasePicture(
        header=_header("BasePicture"),
        name="Demo",
        program_name="Demo",
        moduledef=ModuleDef(),
    )
    attachments = GraphicsAttachments(file_name="Demo.g")
    graph = ProjectGraph(graphics_attachments={"Demo": attachments})
    other = BasePicture(header=_header("Other"), name="Other", moduledef=ModuleDef())

    assert graph.graphics_attachments_for(picture) is attachments
    assert graph.graphics_attachments_for(other) is EMPTY_GRAPHICS_ATTACHMENTS


def test_graphics_attachments_for_an_indexed_picture_uses_its_identity_match() -> None:
    picture = BasePicture(header=_header("Demo"), name="Demo", moduledef=ModuleDef())
    attachments = GraphicsAttachments(file_name="Demo.g")
    graph = project_graph_from_pictures({"Demo": picture})
    graph.graphics_attachments["Demo"] = attachments

    assert graph.graphics_attachments_for(picture) is attachments


def test_program_identity_falls_back_to_the_header_name() -> None:
    named = BasePicture(header=_header("BasePicture"), name="Demo", moduledef=ModuleDef())
    unnamed = BasePicture(header=_header("BasePicture"), moduledef=ModuleDef())

    assert program_identity(named) == "Demo"
    assert program_identity(unnamed) == "BasePicture"
