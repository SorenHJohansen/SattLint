"""Analyzer-facing views derived from the loaded parser project.

The parser project and its ``ProjectIndex`` are the source of truth. SattLint
keeps no second copy of the program registry, definitions, dependencies, or
source files. Analyzer traversal still consumes a single ``BasePicture`` and a
few unit-level maps that the parser's public target view does not materialize
as AST nodes, so this small adapter derives those values on demand from the
programs in the project. It stores no state of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from sattlint.parser_api import (
    BasePicture,
    DataType,
    ModuleTypeDef,
    SattLineProgram,
    SattLineProject,
)

from ..utils.casefolding import unit_key
from .program_identity import program_identity


@dataclass(frozen=True)
class RootOrigin:
    """Source path and library that identify one loaded unit."""

    source_path: Path | None = None
    library_name: str | None = None

    @property
    def origin_file(self) -> str | None:
        return self.source_path.name if self.source_path is not None else None


def _source_library(program: SattLineProgram) -> str | None:
    """The library name recorded for a program, matching the loader fallback."""
    if program.library:
        return program.library
    source_path = program.source_path
    if source_path is None:
        return None
    return source_path.parent.name or None


def _moduletype_with_origin(
    moduletype: ModuleTypeDef,
    *,
    source_name: str | None,
    library_name: str | None,
) -> ModuleTypeDef:
    """Fill missing provenance on a copy instead of mutating a parser node."""
    origin_file = moduletype.origin_file or source_name
    origin_lib = moduletype.origin_lib or library_name
    if origin_file == moduletype.origin_file and origin_lib == moduletype.origin_lib:
        return moduletype
    return replace(moduletype, origin_file=origin_file, origin_lib=origin_lib)


def _datatype_with_origin(
    datatype: DataType,
    *,
    source_name: str | None,
    library_name: str | None,
) -> DataType:
    """Fill missing provenance on a copy of a record datatype."""
    origin_file = datatype.origin_file or source_name
    origin_lib = datatype.origin_lib or library_name
    if origin_file == datatype.origin_file and origin_lib == datatype.origin_lib:
        return datatype
    return replace(datatype, origin_file=origin_file, origin_lib=origin_lib)


@dataclass(frozen=True, slots=True)
class ProjectView:
    """Derived read-only views over one loaded parser project.

    ``excluded_units`` names units the SattLint load policy rejected or skipped
    (validation failures, graphics attachment failures, and units with no source
    file). The parser project keeps the complete loaded closure; this view hides
    rejected units from analysis exactly as the loader always has.
    """

    project: SattLineProject
    excluded_units: frozenset[str] = frozenset()

    def accepted_programs(self) -> tuple[SattLineProgram, ...]:
        return tuple(
            program for program in self.project.programs().values() if unit_key(program.name) not in self.excluded_units
        )

    def program_pictures(self) -> dict[str, BasePicture]:
        """Accepted program pictures keyed by the parser's own program spelling."""
        return {program.name: program.code for program in self.accepted_programs()}

    def program_names(self) -> tuple[str, ...]:
        return tuple(program.name for program in self.accepted_programs())

    def program_for(self, name: str) -> BasePicture | None:
        try:
            program = self.project.get(name)
        except KeyError:
            return None
        if unit_key(program.name) in self.excluded_units:
            return None
        return program.code

    def program_name_for(self, bp: BasePicture) -> str:
        pictures = self.program_pictures()
        for name, picture in pictures.items():
            if picture is bp:
                return name
        matches = [
            name
            for name, picture in pictures.items()
            if picture.name == bp.name and picture.origin_file == bp.origin_file and picture.origin_lib == bp.origin_lib
        ]
        if len(matches) == 1:
            return matches[0]
        for candidate in (bp.program_name, bp.name, bp.header.name):
            if candidate and self.origin_for_name(candidate) is not None:
                return candidate
        return program_identity(bp)

    def root_origins(self) -> dict[str, RootOrigin]:
        origins: dict[str, RootOrigin] = {}
        for program in self.accepted_programs():
            key = unit_key(program.name)
            origins[key] = RootOrigin(
                source_path=program.source_path,
                library_name=_source_library(program),
            )
        return origins

    def origin_for_name(self, name: str) -> RootOrigin | None:
        try:
            program = self.project.get(name)
        except KeyError:
            return None
        if unit_key(program.name) in self.excluded_units:
            return None
        return RootOrigin(source_path=program.source_path, library_name=_source_library(program))

    def origin_for_basepicture(self, bp: BasePicture) -> RootOrigin | None:
        name = self.program_name_for(bp)
        return self.origin_for_name(name)

    def source_path_for_name(self, name: str) -> Path | None:
        origin = self.origin_for_name(name)
        return None if origin is None else origin.source_path

    def source_path_for_basepicture(self, bp: BasePicture) -> Path | None:
        origin = self.origin_for_basepicture(bp)
        return None if origin is None else origin.source_path

    def library_name_for_name(self, name: str) -> str | None:
        origin = self.origin_for_name(name)
        return None if origin is None else origin.library_name

    def library_name_for_basepicture(self, bp: BasePicture) -> str | None:
        origin = self.origin_for_basepicture(bp)
        return None if origin is None else origin.library_name

    def origin_file_for_name(self, name: str) -> str | None:
        origin = self.origin_for_name(name)
        return None if origin is None else origin.origin_file

    def origin_file_for_basepicture(self, bp: BasePicture) -> str | None:
        origin = self.origin_for_basepicture(bp)
        return None if origin is None else origin.origin_file

    def source_files(self) -> set[Path]:
        return {program.source_path for program in self.accepted_programs() if program.source_path is not None}

    def source_file_libraries(self) -> dict[Path, str]:
        libraries: dict[Path, str] = {}
        for program in self.accepted_programs():
            source_path = program.source_path
            if source_path is None:
                continue
            library = _source_library(program)
            if library:
                libraries[source_path] = library
        return libraries

    def source_dependencies(self) -> dict[str, set[str]]:
        return {
            unit_key(program.name): {unit_key(dependency) for dependency in program.dependencies}
            for program in self.accepted_programs()
        }

    def library_dependencies(self) -> dict[str, set[str]]:
        programs = self.accepted_programs()
        library_by_unit = {unit_key(program.name): _source_library(program) for program in programs}
        dependencies: dict[str, set[str]] = {}
        for program in programs:
            library = _source_library(program)
            if not library:
                continue
            bucket = dependencies.setdefault(unit_key(library), set())
            for dependency in program.dependencies:
                dependency_library = library_by_unit.get(unit_key(dependency))
                if dependency_library:
                    bucket.add(unit_key(dependency_library))
        return dependencies

    def loaded_moduletype_defs(self) -> tuple[ModuleTypeDef, ...]:
        definitions: dict[tuple[str, str, str], ModuleTypeDef] = {}
        for program in self.accepted_programs():
            source_path = program.source_path
            source_name = source_path.name if source_path is not None else None
            library_name = _source_library(program)
            for moduletype in program.code.moduletype_defs:
                definition = _moduletype_with_origin(
                    moduletype,
                    source_name=source_name,
                    library_name=library_name,
                )
                key = (
                    unit_key(definition.origin_lib or ""),
                    unit_key(definition.name),
                    unit_key(definition.origin_file or ""),
                )
                definitions[key] = definition
        return tuple(definitions.values())

    def loaded_datatype_defs(self) -> tuple[DataType, ...]:
        definitions: dict[tuple[str, str, str], DataType] = {}
        for program in self.accepted_programs():
            source_path = program.source_path
            source_name = source_path.name if source_path is not None else None
            library_name = _source_library(program)
            for datatype in program.code.datatype_defs:
                definition = _datatype_with_origin(
                    datatype,
                    source_name=source_name,
                    library_name=library_name,
                )
                key = (
                    unit_key(definition.origin_lib or ""),
                    unit_key(definition.name),
                    unit_key(definition.origin_file or ""),
                )
                definitions[key] = definition
        return tuple(definitions.values())

    def analysis_basepicture(self, base_picture: BasePicture) -> BasePicture:
        """The analyzer view of one picture with the project's definitions.

        Analyzer AST traversal expects the project's datatype and module-type
        definitions beside the root picture. The parser's ``TargetView`` returns
        selected resolved definitions rather than the raw declaration nodes this
        traversal walks, so the adapter supplies the merged picture from the
        same parser programs without storing a second registry.
        """
        resolved = base_picture
        origin = self.origin_for_basepicture(base_picture)
        if origin is not None and origin.origin_file and origin.origin_file != base_picture.origin_file:
            resolved = replace(
                base_picture,
                origin_file=origin.origin_file,
                origin_lib=origin.library_name,
            )
        return replace(
            resolved,
            datatype_defs=list(self.loaded_datatype_defs()),
            moduletype_defs=list(self.loaded_moduletype_defs()),
        )


__all__ = ["ProjectView", "RootOrigin"]
