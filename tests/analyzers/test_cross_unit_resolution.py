"""Cross-unit module-type resolution locked with real project fixtures.

A single-unit fixture cannot express what these cases exist for: a library that
depends on another library that a program depends on, a private type that a
consumer must not reach, and two library roots that declare one name. Each case
is a checked-in ``.slproj`` loaded through the production loader, and the
selection assertions go through the same resolution seam the analyzers use.

The private-only and ambiguous cases also run through the corpus project
harness. Their analyzer output is zero findings and no failure, which is a known
gap: the resolvers now refuse the lookup, but the variable analyzer converts a
failed resolution into an external instance with no user-visible signal. The
manifest pins that measured outcome so a future signal changes the case instead
of passing silently. The resolver outcome itself is asserted directly below.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

from sattlint.analyzers.shared.instance_paths import scoped_analysis_basepicture
from sattlint.application.project import load_project as load_analyzed_target
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleTypeDef
from sattlint.project.io import load_project as load_project_file
from sattlint.resolution.common import resolve_moduletype_def_strict
from sattlint.resolution.moduletype_index import build_moduletype_index
from sattlint.resolution.type_graph import TypeGraph
from tests.corpus.corpus_rules import analyzer_id_for_label
from tests.corpus.project_harness import (
    ProjectManifest,
    ProjectTargetExpectation,
    finding_count_for_target,
    resolve_project_path,
    rule_counts_for_target,
    run_project,
    total_finding_count,
)

CROSS_UNIT_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "project" / "cross-unit"
MANIFESTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "manifests"
_CROSS_UNIT_CASE_IDS = [
    "project-cross-unit-ambiguous",
    "project-cross-unit-chain",
    "project-cross-unit-private-only",
    "project-cross-unit-private-public",
]


@dataclass(frozen=True)
class LoadedTarget:
    """One loaded target picture and the graph the production loader produced."""

    base_picture: BasePicture
    graph: ProjectGraph


def _load_target(case: str, target_name: str) -> LoadedTarget:
    project = load_project_file(CROSS_UNIT_DIR / case / "project.slproj")
    config = project.to_default_merged_config_dict()
    base_picture, graph = load_analyzed_target(config, target_name, refresh_ast=True)
    return LoadedTarget(base_picture=base_picture, graph=graph)


def _resolve(
    loaded: LoadedTarget,
    name: str,
    *,
    current_library: str | None = None,
    current_file: str | None = None,
) -> ModuleTypeDef:
    return resolve_moduletype_def_strict(
        loaded.base_picture,
        name,
        current_library=loaded.base_picture.origin_lib if current_library is None else current_library,
        current_file=loaded.base_picture.origin_file if current_file is None else current_file,
        moduletype_index=build_moduletype_index(loaded.base_picture, loaded.graph),
        library_dependencies=loaded.graph.library_dependencies,
        source_dependencies=loaded.graph.source_dependencies,
    )


def _local_names(moduletype: ModuleTypeDef) -> list[str]:
    return [variable.name for variable in moduletype.localvariables or []]


def test_chain_loads_the_leaf_library_through_the_middle_library() -> None:
    loaded = _load_target("chain", "App")

    assert sorted(loaded.graph.ast_by_name) == ["App", "LeafLib", "MiddleLib"]
    assert loaded.graph.source_dependencies["MIDDLELIB"] == {"LEAFLIB"}
    assert loaded.graph.source_dependencies["APP"] == {"MIDDLELIB"}

    middle = _resolve(loaded, "MiddleType")
    assert (middle.origin_lib, middle.origin_file) == ("libs_middle", "MiddleLib.s")
    assert _local_names(middle) == ["Status", "Output"]

    leaf = _resolve(loaded, "LeafType", current_library=middle.origin_lib, current_file=middle.origin_file)
    assert (leaf.origin_lib, leaf.origin_file) == ("libs_leaf", "LeafLib.s")
    # Each definition owns only its own fields: the middle type does not borrow
    # the leaf type's local, and the leaf type does not borrow the middle one.
    assert _local_names(leaf) == ["Data"]
    assert "Data" not in _local_names(middle)


def test_chain_nested_record_leaves_resolve_from_the_program_picture() -> None:
    loaded = _load_target("chain", "App")

    type_graph = TypeGraph.from_basepicture(loaded.base_picture, root_library=loaded.base_picture.origin_lib)

    leaves = set(type_graph.iter_leaf_field_paths("LeafStatus", library="libs_leaf"))

    assert leaves == {("Code",), ("Detail", "Count")}


def test_private_public_selects_the_public_definition() -> None:
    loaded = _load_target("private-public", "App")

    resolved = _resolve(loaded, "Internal")

    assert (resolved.origin_lib, resolved.origin_file) == ("libs_public", "LibPublic.s")
    assert resolved.is_private is False
    assert _local_names(resolved) == ["PublicLocal"]

    # Scoping keeps both candidates so the resolver, not the scope, decides.
    scoped = scoped_analysis_basepicture(loaded.base_picture, graph=loaded.graph)
    assert {
        (moduletype.origin_lib, moduletype.origin_file, moduletype.is_private) for moduletype in scoped.moduletype_defs
    } == {
        ("libs_owner", "LibOwner.s", True),
        ("libs_public", "LibPublic.s", False),
    }


def test_private_only_does_not_resolve_to_another_units_private_type() -> None:
    loaded = _load_target("private-only", "App")

    with pytest.raises(ValueError, match="private to another unit") as exc_info:
        _resolve(loaded, "Internal")

    message = str(exc_info.value)
    assert "Internal" in message
    assert "LibOwner.s" in message

    scoped = scoped_analysis_basepicture(loaded.base_picture, graph=loaded.graph)
    assert [(moduletype.name, moduletype.is_private) for moduletype in scoped.moduletype_defs] == [("Internal", True)]


def test_two_roots_declaring_one_name_report_ambiguity() -> None:
    loaded = _load_target("ambiguous", "App")

    with pytest.raises(ValueError, match="Ambiguous moduletype 'Shared'") as exc_info:
        _resolve(loaded, "Shared")

    message = str(exc_info.value)
    assert "LibA.s" in message
    assert "LibB.s" in message

    scoped = scoped_analysis_basepicture(loaded.base_picture, graph=loaded.graph)
    # The parser's ordered resolver reads dependency roots in reverse
    # declaration order, so the second library root is visited first.
    assert [(moduletype.origin_lib, moduletype.origin_file) for moduletype in scoped.moduletype_defs] == [
        ("libs_second", "LibB.s"),
        ("libs_first", "LibA.s"),
    ]


def _expected_counts(expected: ProjectTargetExpectation) -> Counter[str]:
    return Counter({analyzer_id_for_label(label): count for label, count in expected["rule_counts"].items()})


def test_cross_unit_manifests_run_through_the_project_runner() -> None:
    paths = sorted(MANIFESTS_DIR.glob("project-cross-unit-*.json"))

    assert [path.stem for path in paths] == _CROSS_UNIT_CASE_IDS

    for path in paths:
        manifest: ProjectManifest = json.loads(path.read_text(encoding="utf-8"))
        run = run_project(resolve_project_path(path, manifest))
        expectation = manifest["expectation"]

        assert run.result.failures == (), f"{manifest['case_id']}: load failures changed"
        assert run.result.analyzer_failures == (), f"{manifest['case_id']}: analyzer failures changed"
        assert total_finding_count(run) == expectation["total_finding_count"]
        for expected in expectation["targets"]:
            assert rule_counts_for_target(run, expected["name"]) == _expected_counts(expected)
            assert finding_count_for_target(run, expected["name"]) == expected["finding_count"]
