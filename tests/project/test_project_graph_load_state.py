"""Ownership of the load bookkeeping a project graph carries.

Timings, diagnostics, and cache provenance are separate mutable values, so a
reader can address one without the others. The graph keeps deprecated flat
views of each field for one release; these tests pin both the ownership and the
delegation.
"""

from __future__ import annotations

import pickle
from pathlib import Path

from sattlint.models.project_graph import ProjectFailure, ProjectGraph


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


def test_deprecated_timing_views_delegate_to_the_owned_value() -> None:
    graph = ProjectGraph()
    graph.timings.load_stage_timings["index"] = 0.25
    graph.timings.graphics_load_timings["attach_graphics"] = 0.5

    assert graph.load_stage_timings is graph.timings.load_stage_timings
    assert graph.graphics_load_timings is graph.timings.graphics_load_timings

    graph.load_stage_timings = {"validate": 0.75}
    graph.graphics_load_timings_by_program = {"Target": {"attach_graphics": 0.5}}

    assert graph.timings.load_stage_timings == {"validate": 0.75}
    assert graph.timings.graphics_load_timings_by_program == {"Target": {"attach_graphics": 0.5}}


def test_deprecated_nested_timing_views_delegate_to_the_owned_value() -> None:
    graph = ProjectGraph()
    graph.timings.load_stage_timings_by_program["Target"] = {"index": 0.25}
    graph.timings.graphics_load_timings_by_program["Target"] = {"attach_graphics": 0.5}

    assert graph.load_stage_timings_by_program == {"Target": {"index": 0.25}}
    assert graph.graphics_load_timings_by_program == {"Target": {"attach_graphics": 0.5}}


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


def test_deprecated_diagnostic_views_delegate_to_the_owned_value() -> None:
    graph = ProjectGraph()
    graph.diagnostics.missing.append("missing")
    graph.diagnostics.warnings.append("warning")
    graph.diagnostics.unavailable_libraries.add("MISSINGLIB")
    graph.diagnostics.suppressed_diagnostics["UNKNOWN_DATATYPE_NAME"] = 1
    graph.diagnostics.root_diagnostics["DUPLICATE_VARIABLE_NAME"] = 1
    graph.diagnostics.failures["A"] = ProjectFailure(name="A", message="failed")

    assert graph.missing is graph.diagnostics.missing
    assert graph.warnings is graph.diagnostics.warnings
    assert graph.unavailable_libraries is graph.diagnostics.unavailable_libraries
    assert graph.suppressed_diagnostics is graph.diagnostics.suppressed_diagnostics
    assert graph.root_diagnostics is graph.diagnostics.root_diagnostics
    assert graph.failures is graph.diagnostics.failures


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


def test_deprecated_provenance_views_delegate_to_the_owned_value() -> None:
    graph = ProjectGraph()

    graph.analysis_cache_key = "project-key"
    graph.analysis_manifest_files = frozenset({Path("programs/Target.s")})
    graph.loaded_from_cache = True

    assert graph.analysis_cache_key == graph.cache_provenance.analysis_cache_key
    assert graph.analysis_manifest_files == graph.cache_provenance.analysis_manifest_files
    assert graph.loaded_from_cache is graph.cache_provenance.loaded_from_cache


def test_a_graph_pickled_with_flat_load_state_restores_into_the_owned_values() -> None:
    state: dict[str, object] = {
        "ast_by_name": {},
        "load_stage_timings": {"index": 0.25},
        "load_stage_timings_by_program": {"Target": {"index": 0.25}},
        "graphics_load_timings": {"attach_graphics": 0.5},
        "graphics_load_timings_by_program": {"Target": {"attach_graphics": 0.5}},
        "missing": ["missing"],
        "warnings": ["warning"],
        "failures": {"A": ProjectFailure(name="A", message="failed")},
        "unavailable_libraries": {"MISSINGLIB"},
        "suppressed_diagnostics": {"UNKNOWN_DATATYPE_NAME": 2},
        "root_diagnostics": {"DUPLICATE_VARIABLE_NAME": 1},
        "analysis_cache_key": "project-key",
        "analysis_manifest_files": frozenset({Path("programs/Target.s")}),
        "loaded_from_cache": True,
    }

    original_keys = set(state)
    restored = ProjectGraph.__new__(ProjectGraph)
    restored.__setstate__(state)

    assert set(state) == original_keys
    assert restored.timings.load_stage_timings == {"index": 0.25}
    assert restored.timings.load_stage_timings_by_program == {"Target": {"index": 0.25}}
    assert restored.timings.graphics_load_timings == {"attach_graphics": 0.5}
    assert restored.timings.graphics_load_timings_by_program == {"Target": {"attach_graphics": 0.5}}
    assert restored.diagnostics.missing == ["missing"]
    assert restored.diagnostics.warnings == ["warning"]
    assert restored.diagnostics.failures == {"A": ProjectFailure(name="A", message="failed")}
    assert restored.diagnostics.unavailable_libraries == {"MISSINGLIB"}
    assert restored.diagnostics.suppressed_diagnostics == {"UNKNOWN_DATATYPE_NAME": 2}
    assert restored.diagnostics.root_diagnostics == {"DUPLICATE_VARIABLE_NAME": 1}
    assert restored.cache_provenance.analysis_cache_key == "project-key"
    assert restored.cache_provenance.analysis_manifest_files == frozenset({Path("programs/Target.s")})
    assert restored.cache_provenance.loaded_from_cache is True
    assert "load_stage_timings" not in vars(restored)
    assert "analysis_cache_key" not in vars(restored)


def test_a_flat_state_with_wrong_value_shapes_restores_to_empty_load_state() -> None:
    state: dict[str, object] = {
        "ast_by_name": {},
        "load_stage_timings": "not a map",
        "load_stage_timings_by_program": ["not", "a", "map"],
        "graphics_load_timings": 7,
        "graphics_load_timings_by_program": 7,
        "missing": "not a list",
        "warnings": ("not", "a", "list"),
        "failures": ["not", "a", "map"],
        "unavailable_libraries": ["NOT", "A", "SET"],
        "suppressed_diagnostics": "not a map",
        "root_diagnostics": 7,
        "analysis_cache_key": 7,
        "analysis_manifest_files": ["not", "a", "set"],
        "loaded_from_cache": "yes",
    }

    restored = ProjectGraph.__new__(ProjectGraph)
    restored.__setstate__(state)

    assert restored.timings.load_stage_timings == {}
    assert restored.timings.load_stage_timings_by_program == {}
    assert restored.timings.graphics_load_timings == {}
    assert restored.timings.graphics_load_timings_by_program == {}
    assert restored.diagnostics.missing == []
    assert restored.diagnostics.warnings == []
    assert restored.diagnostics.failures == {}
    assert restored.diagnostics.unavailable_libraries == set()
    assert restored.diagnostics.suppressed_diagnostics == {}
    assert restored.diagnostics.root_diagnostics == {}
    assert restored.cache_provenance.analysis_cache_key is None
    assert restored.cache_provenance.analysis_manifest_files == frozenset()
    assert restored.cache_provenance.loaded_from_cache is False


def test_a_round_trip_pickle_keeps_the_owned_values() -> None:
    graph = ProjectGraph()
    graph.timings.load_stage_timings["index"] = 0.25
    graph.diagnostics.missing.append("missing")
    graph.cache_provenance.loaded_from_cache = True

    restored = pickle.loads(pickle.dumps(graph))

    assert restored.timings.load_stage_timings == {"index": 0.25}
    assert restored.diagnostics.missing == ["missing"]
    assert restored.cache_provenance.loaded_from_cache is True
