"""The cache keeps its working set and drops what it can never read again."""

from __future__ import annotations

import os
import time
from pathlib import Path

from sattlint import cache as cache_module
from sattlint.cache.classes import AnalysisReportCache
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.project.cache import create_analysis_report_cache


def _age_hours(*paths: Path, hours: float = 2) -> None:
    timestamp = time.time() - hours * 60 * 60
    for path in paths:
        os.utime(path, (timestamp, timestamp))


def test_a_payload_written_before_the_versioned_layout_is_removed(tmp_path: Path) -> None:
    root = tmp_path / "analysis_reports"
    root.mkdir()
    stray = root / "stray.pickle"
    stray.write_bytes(b"x")

    cache = AnalysisReportCache(tmp_path)

    assert not stray.exists()
    assert cache.cache_dir.is_dir()


def test_the_current_generation_is_kept(tmp_path: Path) -> None:
    cache = AnalysisReportCache(tmp_path)
    kept = cache.cache_dir / "kept.pickle"
    kept.write_bytes(b"x")

    AnalysisReportCache(tmp_path)

    assert kept.exists()


def test_stale_analyzer_versions_and_retired_families_are_pruned_after_the_grace_period(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache = AnalysisReportCache(tmp_path / "caches")
    stale_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v1")
    current_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v2")
    unrelated_key = cache_module.compute_analysis_report_cache_key("project-key", "same-cycle", analyzer_version="v1")
    retired_key = cache_module.compute_analysis_report_cache_key(
        "project-key",
        "retired-analyzer",
        analyzer_version="v1",
    )
    presentation_key = cache_module.compute_analysis_report_cache_key("project-key", "@target-presentation")
    completeness_key = cache_module.compute_analysis_report_cache_key("project-key", "@target-completeness")
    custom_key = "custom-key"
    keys = (
        stale_key,
        current_key,
        unrelated_key,
        retired_key,
        presentation_key,
        completeness_key,
        custom_key,
    )
    for key in keys:
        assert cache.save(key, report={"report": key}, files=[source]) is True
    (cache.cache_dir / "notes.txt").write_text("not a cache entry", encoding="utf-8")
    stale_payload = cache.cache_dir / f"{stale_key}.pickle"
    stale_manifest = cache.cache_dir / f"{stale_key}.manifest.json"
    retired_payload = cache.cache_dir / f"{retired_key}.pickle"
    retired_manifest = cache.cache_dir / f"{retired_key}.manifest.json"
    _age_hours(stale_payload, stale_manifest, retired_payload, retired_manifest)

    removed = cache.prune_stale_analyzers(
        {
            "variables": "v2",
            "same-cycle": "v1",
            "@target-presentation": None,
            "@target-completeness": None,
        }
    )

    assert removed == 4
    assert not stale_payload.exists()
    assert not stale_manifest.exists()
    assert not retired_payload.exists()
    assert not retired_manifest.exists()
    assert (cache.cache_dir / f"{current_key}.pickle").exists()
    assert (cache.cache_dir / f"{unrelated_key}.pickle").exists()
    assert (cache.cache_dir / f"{presentation_key}.pickle").exists()
    assert (cache.cache_dir / f"{completeness_key}.pickle").exists()
    assert (cache.cache_dir / f"{custom_key}.pickle").exists()


def test_a_recent_stale_analyzer_entry_is_kept_until_quiet(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache = AnalysisReportCache(tmp_path / "caches")
    stale_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v1")
    assert cache.save(stale_key, report={"report": "old"}, files=[source]) is True

    assert cache.prune_stale_analyzers({"variables": "v2"}) == 0
    assert (cache.cache_dir / f"{stale_key}.pickle").exists()


def test_a_stale_analyzer_entry_with_only_a_payload_is_pruned(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache = AnalysisReportCache(tmp_path / "caches")
    stale_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v1")
    assert cache.save(stale_key, report={"report": "old"}, files=[source]) is True
    payload = cache.cache_dir / f"{stale_key}.pickle"
    manifest = cache.cache_dir / f"{stale_key}.manifest.json"
    _age_hours(payload)
    manifest.unlink()

    assert cache.prune_stale_analyzers({"variables": "v2"}) == 1
    assert not payload.exists()


def test_creating_the_report_cache_prunes_stale_analyzer_versions(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache_dir = tmp_path / "caches"
    cache = AnalysisReportCache(cache_dir)
    stale_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v1")
    assert cache.save(stale_key, report={"report": "old"}, files=[source]) is True
    payload = cache.cache_dir / f"{stale_key}.pickle"
    manifest = cache.cache_dir / f"{stale_key}.manifest.json"
    _age_hours(payload, manifest)

    created = create_analysis_report_cache(
        ConfigDict(**DEFAULT_CONFIG),
        use_cache=True,
        debug_enabled_fn=lambda _cfg: False,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
        analyzer_versions={"variables": "v2"},
    )

    assert created is not None
    assert not payload.exists()
    assert not manifest.exists()


def test_pruning_a_missing_report_cache_directory_is_a_noop(tmp_path: Path) -> None:
    cache = AnalysisReportCache(tmp_path / "caches")
    cache.cache_dir.rmdir()

    assert cache.prune_stale_analyzers({"variables": "v2"}) == 0


def test_creating_the_report_cache_after_its_directory_vanishes_does_not_raise(tmp_path: Path) -> None:
    cache_dir = tmp_path / "caches"
    first = create_analysis_report_cache(
        ConfigDict(**DEFAULT_CONFIG),
        use_cache=True,
        debug_enabled_fn=lambda _cfg: False,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
        analyzer_versions={"variables": "v2"},
    )
    assert first is not None

    first.cache_dir.rmdir()
    second = create_analysis_report_cache(
        ConfigDict(**DEFAULT_CONFIG),
        use_cache=True,
        debug_enabled_fn=lambda _cfg: False,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
        analyzer_versions={"variables": "v2"},
    )

    assert second is first


def test_creating_the_report_cache_without_active_versions_leaves_entries(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache_dir = tmp_path / "caches"
    cache = AnalysisReportCache(cache_dir)
    stale_key = cache_module.compute_analysis_report_cache_key("project-key", "variables", analyzer_version="v1")
    assert cache.save(stale_key, report={"report": "old"}, files=[source]) is True
    payload = cache.cache_dir / f"{stale_key}.pickle"
    manifest = cache.cache_dir / f"{stale_key}.manifest.json"
    _age_hours(payload, manifest)

    created = create_analysis_report_cache(
        ConfigDict(**DEFAULT_CONFIG),
        use_cache=True,
        debug_enabled_fn=lambda _cfg: False,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
    )

    assert created is not None
    assert payload.exists()
    assert manifest.exists()
