"""Program lookup by parser identity through the project view."""

from __future__ import annotations

from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import SattLineProgram, SattLineProject


def _program(name: str) -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        program_name=name,
    )


def test_program_for_resolves_a_mixed_spelling_target() -> None:
    program = _program("Library")
    project = SattLineProject.from_programs({"Library": SattLineProgram(name="Library", code=program)})
    graph = ProjectGraph(project=project)

    assert graph.program_for("library") is project.get("library").code
    assert graph.view.program_names() == ("Library",)


def test_program_for_keeps_casefold_collisions_apart() -> None:
    eszett = _program("Straße")
    ascii_spelling = _program("STRASSE")
    project = SattLineProject.combine(
        (
            SattLineProject.from_programs({"Straße": SattLineProgram(name="Straße", code=eszett)}),
            SattLineProject.from_programs({"STRASSE": SattLineProgram(name="STRASSE", code=ascii_spelling)}),
        )
    )
    graph = ProjectGraph(project=project)

    assert graph.program_for("Straße") is project.get("Straße").code
    assert graph.program_for("STRASSE") is project.get("STRASSE").code
    assert graph.program_for("strasse") is project.get("STRASSE").code
    assert graph.program_for("straße") is project.get("Straße").code
    assert graph.program_for("missing") is None
