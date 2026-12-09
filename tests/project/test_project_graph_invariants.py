"""Project graph invariant tests.

Unique nodes, deterministic dependency edges, missing-dependency tracking,
unavailable-vs-missing distinction and repeated load equivalence.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sattline_parser import parse_source_text as parser_core_parse_source_text

from sattlint.models.project_graph import ProjectGraph, merge_project_basepicture
from sattlint.parser_api import BasePicture
from sattlint.project.parser_adapter import record_missing_library
from tests.helpers.app_menus_support import VALID_SINGLE_FILE


def _picture_named(name: str) -> BasePicture:
    return replace(parser_core_parse_source_text(VALID_SINGLE_FILE), name=name)


@pytest.fixture()
def graph() -> ProjectGraph:
    return ProjectGraph()


@pytest.fixture()
def base_picture() -> BasePicture:
    return parser_core_parse_source_text(VALID_SINGLE_FILE)


def test_index_from_basepic_records_unique_nodes_and_origins(graph: ProjectGraph, base_picture: BasePicture) -> None:
    source_path = Path("/tmp/programs/Invocation.s")
    graph.index_from_basepic(base_picture, source_path=source_path, library_name="programs")

    assert graph.source_files == {source_path}
    root_origin = graph.root_origin_for_basepicture(base_picture)
    assert root_origin is not None
    assert root_origin.source_path == source_path
    assert root_origin.library_name == "programs"


def test_root_origin_resolves_each_program_by_identity(graph: ProjectGraph, base_picture: BasePicture) -> None:
    other = _picture_named("Other")
    first_path = Path("/tmp/lib-a/Invocation.s")
    second_path = Path("/tmp/lib-b/Other.s")

    graph.ast_by_name["Invocation"] = base_picture
    graph.ast_by_name["Other"] = other
    graph.index_from_basepic(base_picture, source_path=first_path, library_name="lib-a", program_name="Invocation")
    graph.index_from_basepic(other, source_path=second_path, library_name="lib-b", program_name="Other")

    first_origin = graph.root_origin_for_basepicture(base_picture)
    second_origin = graph.root_origin_for_basepicture(other)
    assert first_origin is not None
    assert second_origin is not None
    assert first_origin.source_path == first_path
    assert first_origin.library_name == "lib-a"
    assert second_origin.source_path == second_path
    assert second_origin.library_name == "lib-b"

    merged = replace(base_picture, origin_file=base_picture.origin_file, origin_lib=base_picture.origin_lib)
    merged_origin = graph.root_origin_for_basepicture(merged)
    assert merged_origin is not None
    assert merged_origin.source_path == first_path


def test_repeated_indexing_produces_deterministic_keys(graph: ProjectGraph, base_picture: BasePicture) -> None:
    source_path = Path("/tmp/programs/Invocation.s")
    graph.index_from_basepic(base_picture, source_path=source_path, library_name="programs")
    first_keys = tuple(sorted(graph.moduletype_defs.keys()))
    first_sources = set(graph.source_files)

    graph.index_from_basepic(base_picture, source_path=source_path, library_name="programs")
    assert tuple(sorted(graph.moduletype_defs.keys())) == first_keys
    assert set(graph.source_files) == first_sources


def test_merge_project_basepicture_is_deterministic(graph: ProjectGraph, base_picture: BasePicture) -> None:
    graph.index_from_basepic(base_picture, source_path=Path("/tmp/programs/Invocation.s"), library_name="programs")
    first = merge_project_basepicture(base_picture, graph)
    second = merge_project_basepicture(base_picture, graph)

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


def test_library_dependencies_edges_use_language_identity(graph: ProjectGraph) -> None:
    graph.add_library_dependencies("ProgramA", ["LibB", "libc"])
    graph.add_library_dependencies("PROGRAMA", ["LibB"])

    assert graph.library_dependencies["PROGRAMA"] == {"LIBB", "LIBC"}


def test_library_dependencies_skip_an_unnamed_library(graph: ProjectGraph) -> None:
    graph.add_library_dependencies(None, ["LibB"])
    graph.add_library_dependencies("", ["LibB"])

    assert graph.library_dependencies == {}


def test_library_dependencies_skip_an_empty_dependency_name(graph: ProjectGraph) -> None:
    graph.add_library_dependencies("ProgramA", ["", "LibB"])

    assert graph.library_dependencies == {"PROGRAMA": {"LIBB"}}


@pytest.mark.parametrize(
    ("source_path", "library_name"),
    [
        (None, None),
        (Path("/tmp/programs/Invocation.s"), None),
    ],
)
def test_indexing_without_complete_provenance_records_only_what_it_has(
    graph: ProjectGraph,
    base_picture: BasePicture,
    source_path: Path | None,
    library_name: str | None,
) -> None:
    graph.index_from_basepic(base_picture, source_path=source_path, library_name=library_name)

    origin = graph.root_origin_for_basepicture(base_picture)
    assert origin is not None
    assert origin.source_path == source_path
    assert origin.library_name == library_name
    assert graph.source_files == (set() if source_path is None else {source_path})
    assert graph.source_file_libraries == {}


def test_root_origin_views_resolve_by_name_and_by_picture(
    graph: ProjectGraph,
    base_picture: BasePicture,
) -> None:
    source_path = Path("/tmp/programs/Invocation.s")
    graph.index_from_basepic(base_picture, source_path=source_path, library_name="programs")

    assert graph.root_library_name_for_basepicture(base_picture) == "programs"
    assert graph.root_origin_file_for_name("BasePicture") == "Invocation.s"
    assert graph.root_origin_file_for_basepicture(base_picture) == "Invocation.s"


def test_root_origin_is_distinct_for_programs_that_share_the_basepicture_header(graph: ProjectGraph) -> None:
    first = parser_core_parse_source_text(VALID_SINGLE_FILE)
    second = parser_core_parse_source_text(VALID_SINGLE_FILE)
    first_path = Path("/tmp/lib-a/Shared.s")
    second_path = Path("/tmp/lib-b/Shared.s")

    graph.ast_by_name["First"] = replace(first, origin_file="Shared.s", origin_lib="LibA")
    graph.ast_by_name["Second"] = replace(second, origin_file="Shared.s", origin_lib="LibB")
    graph.index_from_basepic(
        graph.ast_by_name["First"], source_path=first_path, library_name="LibA", program_name="First"
    )
    graph.index_from_basepic(
        graph.ast_by_name["Second"], source_path=second_path, library_name="LibB", program_name="Second"
    )

    first_origin = graph.root_origin_for_name("First")
    second_origin = graph.root_origin_for_name("Second")
    assert first_origin is not None and first_origin.source_path == first_path
    assert second_origin is not None and second_origin.source_path == second_path
    first_by_picture = graph.root_origin_for_basepicture(graph.ast_by_name["First"])
    second_by_picture = graph.root_origin_for_basepicture(graph.ast_by_name["Second"])
    assert first_by_picture is not None and first_by_picture.source_path == first_path
    assert second_by_picture is not None and second_by_picture.source_path == second_path
    assert first_by_picture is not None and second_by_picture is not None
    assert first_by_picture is not second_by_picture
