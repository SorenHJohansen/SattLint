# pyright: reportPrivateUsage=false
"""Counter contracts for manifest hashing, report probes, and parser loads."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.application.inspect import load_inspect_target
from sattlint.cache.classes import AnalysisReportCache
from sattlint.core.instrumentation import instrumentation_session
from sattlint.models.measurements import CounterSnapshot
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.loading import load_program_ast
from sattlint.project.parser_adapter import load_parser_projects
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

    with instrumentation_session() as instrumentation:
        snapshot = cache_module.capture_manifest_snapshot([first, second, directory])
        counters = instrumentation.counters

    assert snapshot is not None
    assert counters.files_hashed == 2
    assert counters.bytes_hashed == 14
    assert counters.entries_stated >= 3
    assert counters.root_listings == 1
    assert "cache_manifest" in instrumentation.snapshot().stage_timings.to_dict()

    with instrumentation_session() as validation_session:
        assert cache_module.manifest_snapshot_still_current(snapshot)
        assert cache_module._validate_manifest(snapshot.manifest)

    validation_counters = validation_session.counters
    if os.name == "posix":
        # The bounded POSIX digest memo answers from the same status proof.
        assert validation_counters.files_hashed == 0
        assert validation_counters.bytes_hashed == 0
        assert validation_counters.root_listings == 0
    else:
        # Windows keeps full hashing because its ctime is the creation instant.
        assert validation_counters.files_hashed == 2
        assert validation_counters.bytes_hashed == 14
        assert validation_counters.root_listings == 1
    assert validation_counters.entries_stated >= 6


def test_report_cache_loads_and_validation_record_report_probes(tmp_path: Path) -> None:
    report_cache = AnalysisReportCache(tmp_path / "cache")

    with instrumentation_session() as instrumentation:
        assert report_cache.load("missing") is None
        assert report_cache.load_many_if_current(("first", "second")) is None
        assert report_cache.validate({"version": cache_module.ANALYSIS_REPORT_CACHE_VERSION}) is False

    assert instrumentation.counters.report_probes == 3


def test_production_load_retains_scan_counters_and_parser_cache_counters(tmp_path: Path) -> None:
    project = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(project)

    with instrumentation_session() as instrumentation:
        first = load_inspect_target(cfg, project.program_target)
    first_stages = instrumentation.snapshot().stage_timings.to_dict()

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


def test_parser_adapter_batch_records_parser_load_stats(tmp_path: Path) -> None:
    project = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(project)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    binding = build_parser_binding(cfg, parser_cache_dir=cache_dir)

    with instrumentation_session() as instrumentation:
        results = load_parser_projects(binding, [project.program_target, project.library_target])

    assert all(result.project is not None for result in results.values())
    counters = instrumentation.counters
    assert counters.bytes_hashed > 0
    assert counters.entries_stated > 0
    assert counters.root_listings > 0
    assert counters.ast_cache_hits + counters.ast_cache_misses > 0
    assert counters.parser_cache_enabled is True


def test_graph_counters_are_owned_analysis_state() -> None:
    graph = ProjectGraph(counters=CounterSnapshot(files_hashed=2, bytes_hashed=9))
    assert graph.counters == CounterSnapshot(files_hashed=2, bytes_hashed=9)
    other = ProjectGraph()
    assert other.counters == CounterSnapshot()
