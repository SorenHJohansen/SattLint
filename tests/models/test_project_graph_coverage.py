"""Project graph graphics attachment lookup for unindexed pictures."""

from __future__ import annotations

from sattline_parser.models.ast_model import BasePicture, ModuleDef, ModuleHeader

from sattlint.models.project_graph import (
    EMPTY_GRAPHICS_ATTACHMENTS,
    GraphicsAttachments,
    ProjectGraph,
)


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
    graph = ProjectGraph(
        ast_by_name={"Demo": picture},
        graphics_attachments={"Demo": attachments},
    )

    assert graph.graphics_attachments_for(picture) is attachments
