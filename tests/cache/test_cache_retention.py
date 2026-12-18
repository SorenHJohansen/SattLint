"""The cache keeps its working set and drops what it can never read again."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache.classes import AnalysisReportCache, ASTCache
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.project.cache import create_analysis_report_cache


def _write_payload(cache_dir: Path, stem: str, size: int = 16) -> tuple[Path, Path]:
    payload = cache_dir / f"{stem}.pickle"
    payload.write_bytes(b"x" * size)
    manifest = cache_dir / f"{stem}.manifest.json"
    manifest.write_text(json.dumps({}), encoding="utf-8")
    return payload, manifest


def _age(path: Path, *, days: float) -> None:
    timestamp = time.time() - days * 24 * 60 * 60
    os.utime(path, (timestamp, timestamp))


def _age_hours(*paths: Path, hours: float = 2) -> None:
    timestamp = time.time() - hours * 60 * 60
    for path in paths:
        os.utime(path, (timestamp, timestamp))


def test_entries_used_recently_survive_the_budget(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cache_module, "CACHE_PAYLOAD_BUDGET_BYTES", 100)
    cache = ASTCache(tmp_path)
    recent, recent_manifest = _write_payload(tmp_path, "recent", 80)
    aged, _aged_manifest = _write_payload(tmp_path, "aged", 80)
    _age(aged, days=2)

    removed = cache.prune_over_budget_entries()

    assert removed.ast_payload_entries == 0
    assert recent.exists()
    assert recent_manifest.exists()


def test_older_entries_are_dropped_until_the_family_fits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cache_module, "CACHE_PAYLOAD_BUDGET_BYTES", 100)
    monkeypatch.setattr(cache_module, "CACHE_EVICTION_MIN_AGE_SECONDS", 24 * 60 * 60)
    cache = ASTCache(tmp_path)
    old, old_manifest = _write_payload(tmp_path, "old", 80)
    kept, _kept_manifest = _write_payload(tmp_path, "kept", 80)
    _age(old, days=30)
    _age(old_manifest, days=30)
    _age(kept, days=15)

    removed = cache.prune_over_budget_entries()

    assert removed.ast_payload_entries == 1
    assert removed.ast_manifest_entries == 1
    assert not old.exists()
    assert not old_manifest.exists()
    assert kept.exists()


def test_a_cache_within_budget_is_untouched(tmp_path: Path) -> None:
    cache = ASTCache(tmp_path)
    first, _first_manifest = _write_payload(tmp_path, "first", 8)
    second, _second_manifest = _write_payload(tmp_path, "second", 8)

    removed = cache.prune_over_budget_entries()

    assert removed.removed_entries == 0
    assert first.exists()
    assert second.exists()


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


def test_an_unreachable_graph_generation_is_pruned_once_quiet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache_dir = tmp_path / "caches"
    cache = ASTCache(cache_dir)
    foundation = cache_module.CACHE_FOUNDATION_VERSION
    monkeypatch.setattr(cache_module, "CACHE_FOUNDATION_VERSION", foundation + 1)
    old_key = cache_module.compute_cache_key({})
    cache.save(old_key, project={"generation": "old"}, files=[source])
    monkeypatch.setattr(cache_module, "CACHE_FOUNDATION_VERSION", foundation)
    current_key = cache_module.compute_cache_key({})
    cache.save(current_key, project={"generation": "current"}, files=[source])
    old_payload = cache.cache_dir / f"{old_key}.pickle"
    old_manifest = cache.cache_dir / f"{old_key}.manifest.json"
    _age_hours(old_payload, old_manifest)

    rebuilt = ASTCache(cache_dir)

    result = rebuilt.drain_startup_prune_result()
    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 1
    assert not old_payload.exists()
    assert not old_manifest.exists()
    assert (cache.cache_dir / f"{current_key}.pickle").exists()


def test_a_recent_unreachable_graph_generation_is_kept_until_quiet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache_dir = tmp_path / "caches"
    cache = ASTCache(cache_dir)
    foundation = cache_module.CACHE_FOUNDATION_VERSION
    monkeypatch.setattr(cache_module, "CACHE_FOUNDATION_VERSION", foundation + 1)
    old_key = cache_module.compute_cache_key({})
    cache.save(old_key, project={"generation": "old"}, files=[source])
    monkeypatch.setattr(cache_module, "CACHE_FOUNDATION_VERSION", foundation)
    old_payload = cache.cache_dir / f"{old_key}.pickle"
    old_manifest = cache.cache_dir / f"{old_key}.manifest.json"

    rebuilt = ASTCache(cache_dir)

    assert old_payload.exists()
    assert rebuilt.drain_startup_prune_result().ast_payload_entries == 0
    _age_hours(old_payload, old_manifest)
    result = rebuilt.prune_startup_entries()
    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 1
    assert not old_payload.exists()


def test_legacy_graph_keys_are_pruned_and_custom_keys_are_kept(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    cache_dir = tmp_path / "caches"
    cache = ASTCache(cache_dir)
    legacy_key = "a" * 64
    custom_key = "key"
    cache.save(legacy_key, project={"generation": "legacy"}, files=[source])
    cache.save(custom_key, project={"generation": "custom"}, files=[source])
    legacy_payload = cache.cache_dir / f"{legacy_key}.pickle"
    legacy_manifest = cache.cache_dir / f"{legacy_key}.manifest.json"
    _age_hours(legacy_payload, legacy_manifest)

    rebuilt = ASTCache(cache_dir)

    result = rebuilt.drain_startup_prune_result()
    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 1
    assert not legacy_payload.exists()
    assert (cache.cache_dir / f"{custom_key}.pickle").exists()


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
