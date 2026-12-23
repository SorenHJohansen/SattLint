"""Project view invariants derived from the loaded parser project.

Origins, definitions, dependencies, and source files are derived views over the
parser project rather than stored mirrors. These tests pin their identity rules
and provenance behavior.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sattline_parser import parse_source_text as parser_core_parse_source_text

from sattlint.models.project_graph import ProjectGraph
from sattlint.models.project_view import ProjectView
from sattlint.parser_api import BasePicture, DataType, ModuleHeader, SattLineProgram, SattLineProject
from sattlint.project.parser_adapter import record_missing_library
from sattlint.utils.casefolding import unit_key
from tests.helpers.app_menus_support import VALID_SINGLE_FILE
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _picture_named(name: str) -> BasePicture:
    return replace(parser_core_parse_source_text(VALID_SINGLE_FILE), name=name)


def _record(name: str) -> DataType:
    return DataType(name=name, description=None, datecode=None, var_list=[])


def _picture_with_record(name: str, datatype: DataType) -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[datatype],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )


@pytest.fixture()
def graph() -> ProjectGraph:
    return ProjectGraph()


@pytest.fixture()
def base_picture() -> BasePicture:
    return parser_core_parse_source_text(VALID_SINGLE_FILE)


def test_view_origins_resolve_each_program_by_identity() -> None:
    first = _picture_named("Invocation")
    other = _picture_named("Other")
    first_path = Path("/tmp/lib-a/Invocation.s")
    second_path = Path("/tmp/lib-b/Other.s")
    graph = project_graph_from_pictures(
        {"Invocation": first, "Other": other},
        source_paths={"Invocation": first_path, "Other": second_path},
        libraries={"Invocation": "lib-a", "Other": "lib-b"},
    )

    first_origin = graph.view.origin_for_basepicture(first)
    second_origin = graph.view.origin_for_basepicture(other)
    assert first_origin is not None
    assert second_origin is not None
    assert first_origin.source_path == first_path
    assert first_origin.library_name == "lib-a"
    assert second_origin.source_path == second_path
    assert second_origin.library_name == "lib-b"

    merged = replace(first, origin_file=first.origin_file, origin_lib=first.origin_lib)
    merged_origin = graph.view.origin_for_basepicture(merged)
    assert merged_origin is not None
    assert merged_origin.source_path == first_path


def test_view_definitions_keep_same_name_records_from_different_libraries() -> None:
    first = _record("HeaderRecord")
    second = _record("HEADERRECORD")
    graph = project_graph_from_pictures(
        {
            "First": _picture_with_record("First", first),
            "Second": _picture_with_record("Second", second),
        },
        source_paths={"First": Path("first.s"), "Second": Path("second.s")},
        libraries={"First": "LibraryA", "Second": "LibraryB"},
    )

    definitions = {
        (unit_key(item.origin_lib or ""), unit_key(item.name), unit_key(item.origin_file or "")): item
        for item in graph.view.loaded_datatype_defs()
    }
    first_indexed = definitions[("LIBRARYA", "HEADERRECORD", "FIRST.S")]
    second_indexed = definitions[("LIBRARYB", "HEADERRECORD", "SECOND.S")]
    assert (first_indexed.name, first_indexed.origin_lib) == ("HeaderRecord", "LibraryA")
    assert (second_indexed.name, second_indexed.origin_lib) == ("HEADERRECORD", "LibraryB")
    # Provenance is attached to a copy, not written back into the parser node.
    assert (first.origin_file, first.origin_lib) == (None, None)
    assert (second.origin_file, second.origin_lib) == (None, None)


def test_view_definitions_last_wins_for_the_same_origin() -> None:
    first = _record("HeaderRecord")
    second = _record("HEADERRECORD")
    graph = project_graph_from_pictures(
        {
            "First": _picture_with_record("First", first),
            "Second": _picture_with_record("Second", second),
        },
        source_paths={"First": Path("Shared.s"), "Second": Path("Shared.s")},
        libraries={"First": "LibraryA", "Second": "LibraryA"},
    )

    definitions = {
        (unit_key(item.origin_lib or ""), unit_key(item.name), unit_key(item.origin_file or "")): item
        for item in graph.view.loaded_datatype_defs()
    }
    assert list(definitions) == [("LIBRARYA", "HEADERRECORD", "SHARED.S")]
    assert definitions[("LIBRARYA", "HEADERRECORD", "SHARED.S")].name == "HEADERRECORD"


def test_analysis_basepicture_is_deterministic(base_picture: BasePicture) -> None:
    graph = project_graph_from_pictures(
        {"Invocation": base_picture},
        source_paths={"Invocation": Path("/tmp/programs/Invocation.s")},
        libraries={"Invocation": "programs"},
    )
    first = graph.view.analysis_basepicture(base_picture)
    second = graph.view.analysis_basepicture(base_picture)

    assert first is not base_picture
    assert first.header is base_picture.header
    assert [definition.name for definition in first.datatype_defs] == [
        definition.name for definition in second.datatype_defs
    ]
    assert [definition.name for definition in first.moduletype_defs] == [
        definition.name for definition in second.moduletype_defs
    ]


def test_record_missing_library_records_missing(graph: ProjectGraph) -> None:
    record_missing_library(graph, name="MissingLib", mode="draft")

    assert any("Missing code file for 'MissingLib'" in message for message in graph.diagnostics.missing)
    assert "MISSINGLIB" in graph.diagnostics.unavailable_libraries
    failure = graph.diagnostics.failures["MISSINGLIB"]
    assert failure.name == "MissingLib"
    assert failure.message == graph.diagnostics.missing[0]


def test_record_missing_library_is_reported_like_any_other(graph: ProjectGraph) -> None:
    record_missing_library(graph, name="AlphaUnitL", mode="official")

    assert "ALPHAUNITL" in graph.diagnostics.unavailable_libraries
    assert any("Missing code file for 'AlphaUnitL'" in message for message in graph.diagnostics.missing)


def test_library_dependencies_edges_use_language_identity() -> None:
    graph = project_graph_from_pictures(
        {
            "ProgramA": _picture_named("ProgramA"),
            "LibB": _picture_named("LibB"),
            "LibC": _picture_named("LibC"),
        },
        dependencies={"ProgramA": ("LibB", "libc")},
        source_paths={
            "ProgramA": Path("/tmp/ProgramA/ProgramA.s"),
            "LibB": Path("/tmp/LibB/LibB.s"),
            "LibC": Path("/tmp/LibC/LibC.s"),
        },
    )

    assert graph.view.library_dependencies()["PROGRAMA"] == {"LIBB", "LIBC"}


def test_library_dependencies_skip_an_unnamed_library() -> None:
    graph = project_graph_from_pictures(
        {"ProgramA": _picture_named("ProgramA")},
        dependencies={"ProgramA": ("LibB",)},
        source_paths={"ProgramA": None},
    )

    assert graph.view.library_dependencies() == {}


def test_library_dependencies_skip_an_empty_dependency_name() -> None:
    graph = project_graph_from_pictures(
        {"ProgramA": _picture_named("ProgramA"), "LibB": _picture_named("LibB")},
        dependencies={"ProgramA": ("", "LibB")},
        source_paths={
            "ProgramA": Path("/tmp/ProgramA/ProgramA.s"),
            "LibB": Path("/tmp/LibB/LibB.s"),
        },
    )

    assert graph.view.library_dependencies() == {"PROGRAMA": {"LIBB"}, "LIBB": set()}


@pytest.mark.parametrize(
    ("source_path", "library_name", "expected_library"),
    [
        (None, None, None),
        (Path("/tmp/programs/Invocation.s"), None, "programs"),
    ],
)
def test_view_without_complete_provenance_records_only_what_it_has(
    base_picture: BasePicture,
    source_path: Path | None,
    library_name: str | None,
    expected_library: str | None,
) -> None:
    graph = project_graph_from_pictures(
        {"Invocation": base_picture},
        source_paths={"Invocation": source_path},
        libraries={"Invocation": library_name},
    )

    origin = graph.view.origin_for_basepicture(base_picture)
    assert origin is not None
    assert origin.source_path == source_path
    assert origin.library_name == expected_library
    assert graph.view.source_files() == (set() if source_path is None else {source_path})
    assert graph.view.source_file_libraries() == ({} if source_path is None else {source_path: "programs"})


def test_view_origin_views_resolve_by_name_and_by_picture(base_picture: BasePicture) -> None:
    source_path = Path("/tmp/programs/Invocation.s")
    graph = project_graph_from_pictures(
        {"Invocation": base_picture},
        source_paths={"Invocation": source_path},
        libraries={"Invocation": "programs"},
    )

    assert graph.view.library_name_for_name("Invocation") == "programs"
    assert graph.view.library_name_for_basepicture(base_picture) == "programs"
    assert graph.view.library_name_for_name("Missing") is None
    unknown = _picture_named("Other")
    assert graph.view.library_name_for_basepicture(unknown) is None
    assert graph.view.origin_file_for_name("Invocation") == "Invocation.s"
    assert graph.view.origin_file_for_basepicture(base_picture) == "Invocation.s"
    assert graph.view.source_path_for_name("Invocation") == source_path
    assert graph.view.source_path_for_basepicture(base_picture) == source_path
    assert graph.view.origin_for_name("Missing") is None
    assert graph.view.program_for("Missing") is None


def test_view_origin_is_distinct_for_programs_that_share_the_basepicture_header() -> None:
    first = parser_core_parse_source_text(VALID_SINGLE_FILE)
    second = parser_core_parse_source_text(VALID_SINGLE_FILE)
    first_path = Path("/tmp/lib-a/Shared.s")
    second_path = Path("/tmp/lib-b/Shared.s")
    first_picture = replace(first, origin_file="Shared.s", origin_lib="LibA")
    second_picture = replace(second, origin_file="Shared.s", origin_lib="LibB")
    graph = project_graph_from_pictures(
        {"First": first_picture, "Second": second_picture},
        source_paths={"First": first_path, "Second": second_path},
        libraries={"First": "LibA", "Second": "LibB"},
    )

    first_origin = graph.view.origin_for_name("First")
    second_origin = graph.view.origin_for_name("Second")
    assert first_origin is not None and first_origin.source_path == first_path
    assert second_origin is not None and second_origin.source_path == second_path
    first_by_picture = graph.view.origin_for_basepicture(first_picture)
    second_by_picture = graph.view.origin_for_basepicture(second_picture)
    assert first_by_picture is not None and first_by_picture.source_path == first_path
    assert second_by_picture is not None and second_by_picture.source_path == second_path
    assert first_by_picture is not second_by_picture


def test_view_excludes_failed_units_and_keeps_parser_programs() -> None:
    picture = _picture_named("Invocation")
    project = SattLineProject.from_programs(
        {"Invocation": SattLineProgram(name="Invocation", code=picture, source_path=Path("/tmp/Invocation.s"))}
    )
    view = ProjectView(project, excluded_units=frozenset({unit_key("Invocation")}))

    assert view.program_names() == ()
    assert view.program_for("Invocation") is None
    assert view.source_files() == set()
    assert view.origin_for_name("Invocation") is None


def test_view_source_file_libraries_skip_a_program_without_a_library_name() -> None:
    graph = project_graph_from_pictures(
        {"Root": _picture_named("Root")},
        source_paths={"Root": Path("Root.s")},
    )

    assert graph.view.source_files() == {Path("Root.s")}
    assert graph.view.source_file_libraries() == {}
