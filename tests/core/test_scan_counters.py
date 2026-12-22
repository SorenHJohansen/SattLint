# pyright: reportPrivateUsage=false
"""Counter contracts for manifest hashing, report probes, and parser loads."""

from __future__ import annotations

import pickle
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.application.inspect import load_inspect_target
from sattlint.cache.classes import AnalysisReportCache
from sattlint.core.instrumentation import capture_counters, instrumentation_session
from sattlint.models.measurements import CounterSnapshot
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.loading import load_program_ast
from tests.helpers.equivalence_harness import config_for_project, write_equivalence_project

pytestmark = pytest.mark.unit


def test_manifest_capture_and_validation_count_files_bytes_stats_and_listings(tmp_path: Path) -> None:
    first = tmp_path / "first.bin"
    second = tmp_path / "second.bin"
    first.write_bytes(b"a" * 10)
    second.write_bytes(b"b" * 4)
    directory = tmp_path / "assets"
    directory.mkdir()
    (directory / "one.txt").write_text("x", encoding="utf-8")

    with capture_counters() as counters, instrumentation_session() as instrumentation:
        snapshot = cache_module.capture_manifest_snapshot([first, second, directory])

    assert snapshot is not None
    assert counters.files_hashed == 2
    assert counters.bytes_hashed == 14
    assert counters.entries_stated >= 3
    assert counters.root_listings == 1
    assert "cache_manifest" in instrumentation.snapshot().stage_timings.to_dict()

    with capture_counters() as validation_counters:
        assert cache_module.manifest_snapshot_still_current(snapshot)
        assert cache_module._validate_manifest(snapshot.manifest)

    assert validation_counters.files_hashed == 2
    assert validation_counters.bytes_hashed == 14
    assert validation_counters.entries_stated >= 6
    assert validation_counters.root_listings == 1


def test_report_cache_loads_and_validation_record_report_probes(tmp_path: Path) -> None:
    report_cache = AnalysisReportCache(tmp_path / "cache")

    with capture_counters() as counters:
        assert report_cache.load("missing") is None
        assert report_cache.load_many_if_current(("first", "second")) is None
        assert report_cache.validate({"version": cache_module.ANALYSIS_REPORT_CACHE_VERSION}) is False

    assert counters.report_probes == 3


def test_production_load_retains_scan_counters_and_parser_cache_counters(tmp_path: Path) -> None:
    project = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(project)

    with instrumentation_session() as instrumentation:
        first = load_inspect_target(cfg, project.program_target)
    first_stages = instrumentation.snapshot().stage_timings.to_dict()

    assert first.load_counters == first.graph.counters
    assert first.graph.counters.root_listings > 0
    assert first.graph.counters.entries_stated > 0
    assert first.graph.counters.sidecar_reads > 0
    assert first.graph.counters.ast_cache_misses > 0
    assert first.graph.counters.parser_cache_enabled is True
    assert first.graph.counters.bytes_hashed > 0
    assert first.graph.counters.ast_freeze_ms > 0
    assert {"parser_load", "validate", "index", "cache_manifest", "ast_cache_decode", "ast_cache_freeze"} <= set(
        first_stages
    )

    with instrumentation_session() as second_instrumentation:
        second = load_inspect_target(cfg, project.program_target)
    assert second.graph.counters.ast_cache_hits > 0
    assert second.graph.counters.ast_decode_ms > 0
    assert "parser_load" in second_instrumentation.snapshot().stage_timings.to_dict()

    _picture, review_graph = load_program_ast(cfg, project.program_target)
    assert review_graph.counters.parser_cache_enabled is True
    assert review_graph.counters.ast_cache_hits > 0


def test_graph_counters_survive_pickle_and_legacy_state_gets_the_default() -> None:
    graph = ProjectGraph(counters=CounterSnapshot(files_hashed=2, bytes_hashed=9))
    restored = pickle.loads(pickle.dumps(graph))
    assert restored.counters == CounterSnapshot(files_hashed=2, bytes_hashed=9)
    legacy = ProjectGraph.__new__(ProjectGraph)
    legacy.__setstate__({"ast_by_name": {}})
    assert legacy.counters == CounterSnapshot()
