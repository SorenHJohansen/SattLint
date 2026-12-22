# pyright: reportPrivateUsage=false
"""Focused tests for the cache class implementations."""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import os
import time
from pathlib import Path
from typing import TypeIs

import pytest

from sattlint import cache as cache_module
from sattlint.analyzers._registry_spec_templates import default_spec_templates
from sattlint.cache.classes import AnalysisReportCache
from sattlint.models import _variable_issues as variable_issues_module


def _stored_payload(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _analyzer_versions() -> dict[str, str]:
    return {template.key: template.version for template in default_spec_templates()}


def test_analyzer_version_bump_only_invalidates_that_analyzer() -> None:
    baseline = cache_module.compute_analysis_report_cache_key("project", "variables", analyzer_version="v1")
    unrelated = cache_module.compute_analysis_report_cache_key("project", "same-cycle", analyzer_version="v1")

    assert cache_module.compute_analysis_report_cache_key("project", "variables", analyzer_version="v2") != baseline
    assert cache_module.compute_analysis_report_cache_key("project", "same-cycle", analyzer_version="v1") == unrelated


@pytest.mark.parametrize("analyzer_key", ["variables", "datatype-fields", "dataflow", "icf"])
def test_record_layout_analyzers_carry_a_report_cache_version(analyzer_key: str) -> None:
    """A report whose findings follow record layout resolution must be versioned.

    Without a tag the key is unchanged by the resolution change, so an entry
    computed with the old name-only layouts would be reused.
    """
    assert _analyzer_versions().get(analyzer_key)


def _variable_issue_layout_fingerprint() -> str:
    """Hash the ordered field layout of every variable issue record."""
    layouts = sorted(
        (record.__qualname__, tuple(field.name for field in dataclasses.fields(record)))
        for record in vars(variable_issues_module).values()
        if inspect.isclass(record)
        and dataclasses.is_dataclass(record)
        and record.__module__ == variable_issues_module.__name__
    )
    encoded = "\n".join(f"{name}:{','.join(field_names)}" for name, field_names in layouts)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def test_variable_issue_layout_change_invalidates_cached_variable_reports() -> None:
    """A cached variable report pickles these records by positional field order.

    Adding or reordering a field leaves an older cached record partially
    initialized, so a cache hit raises ``AttributeError`` much later while the
    report is rendered. When the fingerprint below fails, bump the
    ``variables`` and ``datatype-fields`` report cache versions and update the
    expected fingerprint and tags in this test.
    """
    assert _variable_issue_layout_fingerprint() == "5a9a47422408ce18"
    versions = _analyzer_versions()
    assert versions["variables"] == "2026-12-22-parser-adoption-plugins-4"
    assert versions["datatype-fields"] == "2026-12-22-parser-adoption-plugins-4"
    assert versions["same-cycle"] == "2026-12-22-parser-adoption-plugins-4"
    # The string checks model InsertString's third argument through one shared
    # helper, so a stale report could replay the cursor-position reading.
    assert versions["string-capacity"] == "2026-12-22-parser-adoption-plugins-4"
    assert versions["string-style"] == "2026-12-22-parser-adoption-plugins-4"


def test_the_cached_model_version_changes_both_cache_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model shape change must not replay an entry built by the old shape."""
    project_key = cache_module.compute_cache_key({})
    report_key = cache_module.compute_analysis_report_cache_key(project_key, "variables")

    monkeypatch.setattr(cache_module, "CACHE_MODEL_VERSION", cache_module.CACHE_MODEL_VERSION + 1)

    assert cache_module.compute_cache_key({}) != project_key
    assert cache_module.compute_analysis_report_cache_key(project_key, "variables") != report_key


def test_the_resolution_foundation_version_changes_both_cache_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """A resolution-only change must not replay an entry resolved by older logic."""
    project_key = cache_module.compute_cache_key({})
    report_key = cache_module.compute_analysis_report_cache_key(project_key, "variables")
    assert cache_module.compute_cache_key({}) == project_key

    monkeypatch.setattr(cache_module, "CACHE_FOUNDATION_VERSION", cache_module.CACHE_FOUNDATION_VERSION + 1)

    assert cache_module.compute_cache_key({}) != project_key
    assert cache_module.compute_analysis_report_cache_key(project_key, "variables") != report_key


def test_analysis_report_cache_roundtrip(tmp_path: Path) -> None:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;")
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    payload = cache.load("key")
    assert _stored_payload(payload) and payload.get("report") == {"report": True}
    assert cache.validate(payload) is True
    assert cache.validate(payload, fast=True) is True
    assert cache.validate({"version": "wrong"}) is False
    assert cache.validate({"version": cache_module.ANALYSIS_REPORT_CACHE_VERSION}) is False
    assert cache.load("missing") is None


def test_analysis_report_cache_save_failure_and_clear(tmp_path: Path) -> None:
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[tmp_path / "missing.sl"]) is False
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;")
    cache.save("key", report={"report": True}, files=[source])
    cache.save("key3", report={"report": True}, files=[source])
    cache.clear("key3")
    assert cache.load("key3") is None


def test_analysis_report_cache_key_tracks_analyzer_settings() -> None:
    baseline = cache_module.compute_analysis_report_cache_key(
        "proj-key",
        "cyclomatic-complexity",
        analysis_settings={"cyclomatic_module_threshold": 10},
    )

    assert baseline == cache_module.compute_analysis_report_cache_key(
        "proj-key",
        "cyclomatic-complexity",
        analysis_settings={"cyclomatic_module_threshold": 10},
    )
    assert baseline != cache_module.compute_analysis_report_cache_key(
        "proj-key",
        "cyclomatic-complexity",
        analysis_settings={"cyclomatic_module_threshold": 20},
    )


def _age_paths(*paths: Path) -> None:
    """Backdate paths beyond the foreign-generation grace period."""
    old = time.time() - 2 * 60 * 60
    for path in paths:
        os.utime(path, (old, old))


def test_report_cache_removes_entries_from_another_generation(tmp_path: Path) -> None:
    root = tmp_path / "caches" / "analysis_reports"
    stale = root / "v0-p0.0.1"
    stale.mkdir(parents=True)
    entry = stale / "entry.pickle"
    entry.write_bytes(b"stale")
    _age_paths(stale, entry)

    cache = AnalysisReportCache(tmp_path / "caches")

    assert cache.cache_dir.is_dir()
    assert not stale.exists()
    assert cache.drain_startup_pruned_entries() == 1


def test_report_cache_keeps_a_foreign_generation_that_is_still_being_written(tmp_path: Path) -> None:
    """A second process may own another generation; its fresh entries survive."""
    root = tmp_path / "caches" / "analysis_reports"
    foreign = root / "v0-p0.0.1"
    foreign.mkdir(parents=True)
    _age_paths(foreign)
    entry = foreign / "entry.pickle"
    entry.write_bytes(b"live")

    cache = AnalysisReportCache(tmp_path / "caches")

    assert entry.exists()
    assert cache.drain_startup_pruned_entries() == 0
