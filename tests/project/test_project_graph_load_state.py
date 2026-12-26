"""Ownership of the load bookkeeping a project graph carries.

Timings, diagnostics, and cache provenance are separate mutable values, so a
reader can address one without the others. The graph carries only SattLint's
analysis state; parser-owned facts live on the attached parser project.
"""

from __future__ import annotations

from pathlib import Path

from sattlint.models.project_graph import ProjectFailure, ProjectGraph
from sattlint.utils.casefolding import unit_key
from tests.helpers.parser_project_graph import blank_picture, project_graph_from_pictures


def test_the_graph_owns_three_separate_load_values() -> None:
    graph = ProjectGraph()

    assert graph.timings is not graph.diagnostics
    assert graph.diagnostics is not graph.cache_provenance
    assert graph.timings is not graph.cache_provenance


def test_two_graphs_own_independent_timing_values() -> None:
    first = ProjectGraph()
    second = ProjectGraph()

    first.timings.load_stage_timings["index"] = 0.25

    assert first.timings is not second.timings
    assert second.timings.load_stage_timings == {}


def test_timings_record_copies_the_accumulators() -> None:
    graph = ProjectGraph()
    stages = {"index": 0.25}
    stages_by_program = {"Target": {"index": 0.25}}
    graphics = {"attach_graphics": 0.5}
    graphics_by_program = {"Target": {"attach_graphics": 0.5}}

    graph.timings.record(
        stages=stages,
        stages_by_program=stages_by_program,
        graphics=graphics,
        graphics_by_program=graphics_by_program,
    )

    stages["index"] = 99.0
    stages_by_program["Target"]["index"] = 99.0
    graphics["attach_graphics"] = 99.0
    graphics_by_program["Target"]["attach_graphics"] = 99.0

    assert graph.timings.load_stage_timings == {"index": 0.25}
    assert graph.timings.load_stage_timings_by_program == {"Target": {"index": 0.25}}
    assert graph.timings.graphics_load_timings == {"attach_graphics": 0.5}
    assert graph.timings.graphics_load_timings_by_program == {"Target": {"attach_graphics": 0.5}}


def test_timings_and_diagnostics_are_independently_owned() -> None:
    graph = ProjectGraph()
    graph.timings.graphics_load_timings["attach_graphics"] = 0.5
    graph.diagnostics.suppressed_diagnostics["UNKNOWN_DATATYPE_NAME"] = 2
    graph.diagnostics.missing.append("A source is unavailable")
    graph.diagnostics.warnings.append("A notice")
    graph.diagnostics.unavailable_libraries.add("MISSINGLIB")
    graph.diagnostics.root_diagnostics["DUPLICATE_VARIABLE_NAME"] = 1
    graph.diagnostics.failures["A"] = ProjectFailure(name="A", message="parse failed")

    assert graph.timings is not graph.diagnostics
    assert graph.timings.load_stage_timings == {}
    assert graph.timings.load_stage_timings_by_program == {}
    assert graph.timings.graphics_load_timings == {"attach_graphics": 0.5}
    assert graph.timings.graphics_load_timings_by_program == {}
    assert graph.diagnostics.missing == ["A source is unavailable"]


def test_recording_diagnostics_leaves_the_timing_value_untouched() -> None:
    graph = ProjectGraph()
    graph.timings.load_stage_timings["index"] = 0.25
    before = {
        "stages": dict(graph.timings.load_stage_timings),
        "stages_by_program": dict(graph.timings.load_stage_timings_by_program),
        "graphics": dict(graph.timings.graphics_load_timings),
        "graphics_by_program": dict(graph.timings.graphics_load_timings_by_program),
    }

    graph.diagnostics.record_failure(ProjectFailure(name="A", message="parse failed"))
    graph.diagnostics.record_unavailable_library(ProjectFailure(name="B", message="code file is missing"))

    assert graph.timings.load_stage_timings == before["stages"]
    assert graph.timings.load_stage_timings_by_program == before["stages_by_program"]
    assert graph.timings.graphics_load_timings == before["graphics"]
    assert graph.timings.graphics_load_timings_by_program == before["graphics_by_program"]
    assert graph.diagnostics.missing == ["parse failed", "code file is missing"]


def test_cache_provenance_is_its_own_value() -> None:
    graph = ProjectGraph()
    graph.cache_provenance.analysis_cache_key = "project-key"
    graph.cache_provenance.analysis_manifest_files = frozenset({Path("programs/Target.s")})
    graph.cache_provenance.loaded_from_cache = True

    other = ProjectGraph()

    assert graph.cache_provenance is not other.cache_provenance
    assert other.cache_provenance.analysis_cache_key is None
    assert other.cache_provenance.analysis_manifest_files == frozenset()
    assert other.cache_provenance.loaded_from_cache is False
    assert graph.timings.load_stage_timings == {}
    assert graph.diagnostics.missing == []


def test_the_graph_attaches_the_parser_project_as_its_primary_model() -> None:
    graph = project_graph_from_pictures({"Target": blank_picture("Target")})

    assert graph.project.get("Target").name == "Target"
    assert graph.view.program_names() == ("Target",)


def test_the_view_hides_a_failed_unit_without_removing_the_parser_program() -> None:
    graph = project_graph_from_pictures({"Target": blank_picture("Target")})
    graph.diagnostics.record_failure(ProjectFailure(name="Target", message="Target could not be prepared"))

    assert graph.project.get("Target") is not None
    assert graph.view.program_for("Target") is None
    assert unit_key("Target") in graph.diagnostics.failures
