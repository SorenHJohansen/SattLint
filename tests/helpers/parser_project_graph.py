"""Build ``ProjectGraph`` test fixtures around a real parser project."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleHeader, SattLineProgram, SattLineProject
from sattlint.utils.casefolding import unit_key


def blank_picture(name: str) -> BasePicture:
    """A minimal parsed-picture stand-in with a stable program identity."""
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name=name,
        program_name=name,
    )


def project_graph_from_pictures(
    pictures: Mapping[str, BasePicture],
    *,
    dependencies: Mapping[str, Iterable[str]] | None = None,
    source_paths: Mapping[str, Path | None] | None = None,
    libraries: Mapping[str, str | None] | None = None,
    diagnostics: LoadDiagnostics | None = None,
) -> ProjectGraph:
    """Build a loaded-state fixture from named program pictures."""
    dependency_map = {key: tuple(names) for key, names in (dependencies or {}).items()}
    programs: dict[str, SattLineProgram] = {}
    for name, picture in pictures.items():
        programs[name] = SattLineProgram(
            name=name,
            code=picture,
            dependencies=dependency_map.get(name, dependency_map.get(unit_key(name), ())),
            source_path=None if source_paths is None else source_paths.get(name),
            library=None if libraries is None else libraries.get(name),
        )
    return ProjectGraph(
        project=SattLineProject.from_programs(programs),
        diagnostics=LoadDiagnostics() if diagnostics is None else diagnostics,
    )


def project_graph_with_sources(
    sources: Iterable[Path],
    *,
    libraries: Mapping[Path, str] | None = None,
) -> ProjectGraph:
    """Build a loaded-state fixture whose accepted programs own *sources*."""
    paths = tuple(sources)
    stem_counts: dict[str, int] = {}
    for path in paths:
        stem_counts[unit_key(path.stem)] = stem_counts.get(unit_key(path.stem), 0) + 1
    used: set[str] = set()
    programs: dict[str, SattLineProgram] = {}
    for path in paths:
        base_name = path.stem
        name = base_name
        if stem_counts[unit_key(base_name)] > 1 or unit_key(base_name) in used:
            index = 1
            while unit_key(f"{base_name}{index}") in used or unit_key(f"{base_name}{index}") in {
                unit_key(path.stem) for path in paths
            }:
                index += 1
            name = f"{base_name}{index}"
        used.add(unit_key(name))
        library = None if libraries is None else libraries.get(path)
        programs[name] = SattLineProgram(
            name=name,
            code=blank_picture(name),
            source_path=path,
            library=library,
        )
    return ProjectGraph(project=SattLineProject.from_programs(programs))


__all__ = ["blank_picture", "project_graph_from_pictures", "project_graph_with_sources"]
