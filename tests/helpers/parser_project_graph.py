"""Attach a parser project to hand-built ``ProjectGraph`` test fixtures."""

from __future__ import annotations

from sattlint.models.project_graph import ProgramIndex, ProjectGraph
from sattlint.parser_api import SattLineProgram, SattLineProject
from sattlint.utils.casefolding import unit_key


def attach_parser_project(graph: ProjectGraph) -> ProjectGraph:
    """Build the parser project from *graph* and align graph ASTs with it.

    ``SattLineProject.from_programs`` freezes a copy of every program AST. The
    parser index and the graph must share those frozen declaration objects, as
    a loaded project does, so the graph's ``ast_by_name`` values are replaced
    with the project's program code after the project is built.
    """
    name_by_key: dict[str, str] = {}
    for name in graph.ast_by_name:
        name_by_key.setdefault(unit_key(name), name)

    programs: dict[str, SattLineProgram] = {}
    for name, picture in graph.ast_by_name.items():
        dependency_keys = graph.source_dependencies.get(unit_key(name), ())
        dependency_names = tuple(
            sorted(
                (name_by_key.get(unit_key(dependency), dependency) for dependency in dependency_keys),
                key=unit_key,
            )
        )
        library = getattr(picture, "origin_lib", None) or graph.root_library_name_for_name(name)
        programs[name] = SattLineProgram(
            name=name,
            code=picture,
            dependencies=dependency_names,
            library=library,
        )

    project = SattLineProject.from_programs(programs)
    code_by_name = {program.name: program.code for program in project.programs().values()}
    graph.ast_by_name = ProgramIndex({name: code_by_name[name] for name in graph.ast_by_name})
    graph.parser_project = project
    return graph


__all__ = ["attach_parser_project"]
