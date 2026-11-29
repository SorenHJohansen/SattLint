# These tests deliberately exercise private analyzer index seams.
# pyright: reportPrivateUsage=false
"""One shared module-type index builder for every analyzer consumer.

The consumers differ in which definitions they admit and whether a definition
that arrives from two sources is kept twice, so the equivalence test compares
each consumer's result with the builder configured the way that consumer needs
it. The identity assertions pin the language rules independently of the builder:
same name in two libraries stays two definitions, the analyzed picture comes
first, and names that differ only by Unicode case folding stay apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sattline_parser.models.ast_model import BasePicture, ModuleHeader, ModuleTypeDef

from sattlint.analyzers.icf.analyzer import _moduletype_index_for
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.analyzers.string_inference import _candidate_moduletype_index
from sattlint.analyzers.variables import _build_variable_analysis_artifacts
from sattlint.core._semantic_index import SemanticIndexBuilder
from sattlint.models.project_graph import ProjectGraph, merge_project_basepicture
from sattlint.resolution.moduletype_index import build_moduletype_index
from sattlint.utils.casefolding import identifier_key

_PUMP_KEY = identifier_key("Pump")
_LOWER_SHARP_S_KEY = identifier_key("Straße")
_UPPER_SHARP_S_KEY = identifier_key("STRASSE")


@dataclass(frozen=True)
class _IndexFixture:
    """A root unit, a dependency unit, and the merged view analyzers receive."""

    root_picture: BasePicture
    merged_picture: BasePicture
    graph: ProjectGraph
    root_pump: ModuleTypeDef
    dependency_pump: ModuleTypeDef
    lower_sharp_s: ModuleTypeDef
    upper_sharp_s: ModuleTypeDef
    root_heater: ModuleTypeDef
    dependency_valve: ModuleTypeDef


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _moduletype(name: str, library: str, file_name: str) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        origin_lib=library,
        origin_file=file_name,
    )


def _fixture() -> _IndexFixture:
    root_pump = _moduletype("Pump", "LibA", "Pump.s")
    lower_sharp_s = _moduletype("Straße", "LibA", "Pump.s")
    upper_sharp_s = _moduletype("STRASSE", "LibA", "Pump.s")
    root_heater = _moduletype("Heater", "LibA", "Root.s")
    dependency_pump = _moduletype("Pump", "LibB", "PumpDependency.s")
    dependency_valve = _moduletype("Valve", "LibB", "Valve.s")

    root_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduletype_defs=[root_pump, lower_sharp_s, upper_sharp_s, root_heater],
        submodules=[],
    )
    dependency_picture = BasePicture(
        header=_header("PumpDependency"),
        name="PumpDependency",
        moduletype_defs=[dependency_pump, dependency_valve],
        submodules=[],
    )

    graph = ProjectGraph()
    # The loader indexes a program's dependencies before the consumer that
    # declares them, so the graph order is post-order, not target order.
    graph.ast_by_name["PumpDependency"] = dependency_picture
    graph.ast_by_name["Root"] = root_picture
    graph.index_from_basepic(
        dependency_picture,
        source_path=Path("PumpDependency.s"),
        library_name="LibB",
        program_name="PumpDependency",
    )
    graph.index_from_basepic(
        root_picture,
        source_path=Path("Root.s"),
        library_name="LibA",
        program_name="Root",
    )

    return _IndexFixture(
        root_picture=root_picture,
        merged_picture=merge_project_basepicture(root_picture, graph),
        graph=graph,
        root_pump=root_pump,
        dependency_pump=dependency_pump,
        lower_sharp_s=lower_sharp_s,
        upper_sharp_s=upper_sharp_s,
        root_heater=root_heater,
        dependency_valve=dependency_valve,
    )


def _identity(moduletype: ModuleTypeDef) -> tuple[str, str, str]:
    return (
        identifier_key(moduletype.name),
        identifier_key(moduletype.origin_lib or ""),
        identifier_key(moduletype.origin_file or ""),
    )


def _identities(definitions: list[ModuleTypeDef] | tuple[ModuleTypeDef, ...]) -> set[tuple[str, str, str]]:
    return {_identity(definition) for definition in definitions}


def test_builder_keeps_duplicate_names_from_different_libraries() -> None:
    fixture = _fixture()

    index = build_moduletype_index(fixture.root_picture, fixture.graph)

    assert index[_PUMP_KEY] == [fixture.root_pump, fixture.dependency_pump]
    assert _identities(index[_PUMP_KEY]) == {
        ("PUMP", "LIBA", "PUMP.S"),
        ("PUMP", "LIBB", "PUMPDEPENDENCY.S"),
    }


def test_root_picture_definitions_precede_graph_definitions() -> None:
    fixture = _fixture()

    root_only = build_moduletype_index(fixture.root_picture, None, include_graph=False)
    root_and_graph = build_moduletype_index(fixture.root_picture, fixture.graph)

    assert fixture.dependency_valve not in [definition for defs in root_only.values() for definition in defs]
    assert root_and_graph[_PUMP_KEY] == [fixture.root_pump, fixture.dependency_pump]


def test_case_distinct_names_keep_distinct_keys() -> None:
    fixture = _fixture()

    index = build_moduletype_index(fixture.root_picture, fixture.graph)

    assert _LOWER_SHARP_S_KEY != _UPPER_SHARP_S_KEY
    assert index[_LOWER_SHARP_S_KEY] == [fixture.lower_sharp_s]
    assert index[_UPPER_SHARP_S_KEY] == [fixture.upper_sharp_s]


def test_builder_dedupes_a_definition_present_in_both_sources() -> None:
    fixture = _fixture()

    # The merged view already holds every graph definition, so adding the graph
    # again would repeat each one without artifact deduplication.
    deduped = build_moduletype_index(fixture.merged_picture, fixture.graph)
    repeated = build_moduletype_index(fixture.merged_picture, fixture.graph, dedupe_artifacts=False)

    assert _identities(deduped[_PUMP_KEY]) == {
        ("PUMP", "LIBA", "PUMP.S"),
        ("PUMP", "LIBB", "PUMPDEPENDENCY.S"),
    }
    assert len(deduped[_PUMP_KEY]) == 2
    assert len(repeated[_PUMP_KEY]) == 4


def test_builder_library_filter_keeps_only_named_libraries() -> None:
    fixture = _fixture()

    index = build_moduletype_index(fixture.root_picture, fixture.graph, libraries=["libb"])

    assert list(index) == [_PUMP_KEY, identifier_key("Valve")]
    assert index[_PUMP_KEY] == [fixture.dependency_pump]


def test_builder_candidates_replace_the_collected_sources() -> None:
    fixture = _fixture()

    index = build_moduletype_index(
        fixture.root_picture,
        fixture.graph,
        candidates=[fixture.upper_sharp_s],
    )

    assert index == {_UPPER_SHARP_S_KEY: [fixture.upper_sharp_s]}


def test_migrated_indexes_match_the_shared_builder() -> None:
    fixture = _fixture()
    expected = build_moduletype_index(fixture.merged_picture, fixture.graph)

    assert _candidate_moduletype_index(fixture.merged_picture, fixture.graph) == {
        key: tuple(definitions) for key, definitions in expected.items()
    }

    resolver = ContractResolver(fixture.merged_picture, fixture.graph)
    assert resolver._moduletype_index == build_moduletype_index(
        fixture.merged_picture,
        fixture.graph,
        dedupe_artifacts=False,
    )

    variables = _build_variable_analysis_artifacts(fixture.merged_picture).typedef_index
    assert variables == {
        key: tuple(definitions)
        for key, definitions in build_moduletype_index(
            fixture.merged_picture,
            None,
            include_graph=False,
            dedupe_artifacts=False,
        ).items()
    }

    icf_index = _moduletype_index_for(fixture.graph)
    assert icf_index == build_moduletype_index(
        None,
        fixture.graph,
        candidates=(
            moduletype for picture in fixture.graph.ast_by_name.values() for moduletype in picture.moduletype_defs
        ),
        dedupe_artifacts=False,
    )

    semantic_index = SemanticIndexBuilder(fixture.merged_picture).build().moduletype_index
    assert semantic_index == build_moduletype_index(
        fixture.merged_picture,
        None,
        include_graph=False,
        dedupe_artifacts=False,
    )

    # The production picture carries the dependency definitions too, so the
    # picture-only indexes see the same duplicate name from both libraries.
    assert _identities(variables[_PUMP_KEY]) == _identities(resolver._moduletype_index[_PUMP_KEY])
    assert _identities(icf_index[_PUMP_KEY] if icf_index is not None else []) == _identities(expected[_PUMP_KEY])
