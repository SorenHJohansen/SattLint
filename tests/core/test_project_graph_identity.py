"""Program lookup by parser identity in the project graph."""

from __future__ import annotations

from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.models.project_graph import ProjectGraph


def _program(name: str) -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        program_name=name,
    )


def test_program_for_resolves_a_mixed_spelling_target() -> None:
    program = _program("Library")
    graph = ProjectGraph(ast_by_name={"Library": program})

    assert graph.program_for("library") is program
    # Callers that still use the mapping directly see the same fallback.
    assert graph.ast_by_name.get("library") is program
    assert graph.ast_by_name["library"] is program
    assert "library" in graph.ast_by_name
    # Keys keep the loader's spelling for iteration and reporting.
    assert list(graph.ast_by_name) == ["Library"]


def test_program_for_keeps_casefold_collisions_apart() -> None:
    eszett = _program("Straße")
    ascii_spelling = _program("STRASSE")
    graph = ProjectGraph(ast_by_name={"Straße": eszett, "STRASSE": ascii_spelling})

    assert graph.program_for("Straße") is eszett
    assert graph.program_for("STRASSE") is ascii_spelling
    # A raw-spelling miss that is a different identity must not fall back to
    # the other program.
    assert graph.program_for("strasse") is ascii_spelling
    assert graph.program_for("straße") is eszett
    assert graph.program_for("missing") is None


def test_plain_dict_construction_gets_identity_lookup() -> None:
    program = _program("Library")
    graph = ProjectGraph()
    graph.ast_by_name.update({"Library": program})

    assert graph.program_for("LIBRARY") is program
