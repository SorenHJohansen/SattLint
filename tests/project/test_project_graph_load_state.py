"""Ownership of the load bookkeeping a project graph carries.

Timings, diagnostics, and cache provenance are separate mutable values, so a
reader can address one without the others. The graph keeps deprecated flat
views of each field for one release; these tests pin both the ownership and the
delegation.
"""

from __future__ import annotations

import pickle

from sattlint.models.project_graph import ProjectGraph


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


def test_a_graph_pickled_with_flat_timings_restores_into_the_owned_value() -> None:
    state: dict[str, object] = {
        "ast_by_name": {},
        "load_stage_timings": {"index": 0.25},
        "load_stage_timings_by_program": {"Target": {"index": 0.25}},
        "graphics_load_timings": {"attach_graphics": 0.5},
        "graphics_load_timings_by_program": {"Target": {"attach_graphics": 0.5}},
    }

    restored = ProjectGraph.__new__(ProjectGraph)
    restored.__setstate__(state)

    assert restored.timings.load_stage_timings == {"index": 0.25}
    assert restored.timings.load_stage_timings_by_program == {"Target": {"index": 0.25}}
    assert restored.timings.graphics_load_timings == {"attach_graphics": 0.5}
    assert restored.timings.graphics_load_timings_by_program == {"Target": {"attach_graphics": 0.5}}


def test_a_round_trip_pickle_keeps_the_timing_value() -> None:
    graph = ProjectGraph()
    graph.timings.load_stage_timings["index"] = 0.25

    restored = pickle.loads(pickle.dumps(graph))

    assert restored.timings.load_stage_timings == {"index": 0.25}
