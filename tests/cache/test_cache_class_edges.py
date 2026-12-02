# pyright: reportPrivateUsage=false
"""Startup pruning, generation cleanup, and report verdicts at their edges.

These tests prove the decisions made around a stored entry: what a startup
sweep removes and counts, which foreign generation is left alone, when a
manifest verdict is remembered, and which payload is refused because it
disagrees with the manifest that describes it.
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest

from sattlint import cache as cache_module
from sattlint.cache import classes as cache_classes
from sattlint.cache.classes import AnalysisReportCache, ASTCache


def _source(tmp_path: Path, name: str = "mod.sl", text: str = "x := 1;") -> Path:
    source = tmp_path / name
    source.write_text(text, encoding="utf-8")
    return source


def _age(*paths: Path) -> None:
    old = time.time() - 2 * 60 * 60
    for path in paths:
        os.utime(path, (old, old))


def test_a_manifest_identity_needs_well_formed_revisions() -> None:
    assert cache_classes._manifest_identity({"path": [1, 2]}) is None
    assert cache_classes._manifest_identity({"path": [1, 2, "digest"]}) == (("path", 1, 2, "digest"),)


def test_an_unreadable_generation_has_no_write_instant(tmp_path: Path) -> None:
    assert cache_classes._newest_generation_write(tmp_path / "missing") is None


@pytest.mark.skipif(os.name != "posix", reason="a dangling entry needs POSIX symlink semantics")
def test_a_dangling_entry_does_not_hide_the_generation_write_instant(tmp_path: Path) -> None:
    generation = tmp_path / "generation"
    generation.mkdir()
    (generation / "dangling").symlink_to(tmp_path / "missing")

    assert cache_classes._newest_generation_write(generation) == generation.stat().st_mtime


def test_a_prune_failure_after_a_successful_save_does_not_fail_the_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")

    def fail_prune(*, now: float | None = None) -> cache_module.CachePruneResult:
        del now
        raise OSError("the cache family is busy")

    monkeypatch.setattr(cache, "prune_over_budget_entries", fail_prune)

    cache.save("key", project={"generation": 1}, files=[source])

    payload = cast("dict[str, object] | None", cache.load_validated("key"))
    assert payload is not None and payload["project"] == {"generation": 1}


def test_startup_prune_removes_a_payload_and_its_invalid_manifest(tmp_path: Path) -> None:
    cache = ASTCache(tmp_path / "caches")
    payload = cache.cache_dir / "key.pickle"
    manifest = cache.cache_dir / "key.manifest.json"
    payload.write_bytes(b"junk")
    manifest.write_bytes(b"junk")

    result = cache.prune_startup_entries()

    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 1
    assert not payload.exists()
    assert not manifest.exists()


def test_startup_prune_removes_a_partial_write_without_counting_it(tmp_path: Path) -> None:
    cache = ASTCache(tmp_path / "caches")
    partial = cache.cache_dir / "entry.pickle.123.tmp"
    partial.write_bytes(b"half a payload")

    result = cache.prune_startup_entries()

    assert not partial.exists()
    assert result.removed_entries == 0


def test_a_payload_that_cannot_be_removed_is_not_counted_but_its_manifest_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ASTCache(tmp_path / "caches")
    payload = cache.cache_dir / "key.pickle"
    manifest = cache.cache_dir / "key.manifest.json"
    payload.write_bytes(b"junk")
    manifest.write_bytes(b"junk")
    real_remove = cache_module._remove_file

    def keep_payload(path: Path) -> bool:
        return False if path == payload else real_remove(path)

    monkeypatch.setattr(cache_module, "_remove_file", keep_payload)

    result = cache.prune_startup_entries()

    assert result.ast_payload_entries == 0
    assert result.ast_manifest_entries == 1
    assert payload.exists()
    assert not manifest.exists()


def test_a_stray_manifest_that_cannot_be_removed_is_left_uncounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ASTCache(tmp_path / "caches")
    first = cache.cache_dir / "first.manifest.json"
    second = cache.cache_dir / "second.manifest.json"
    first.write_bytes(b"{}")
    second.write_bytes(b"{}")
    real_remove = cache_module._remove_file

    def fail_first(path: Path) -> bool:
        return False if path == first else real_remove(path)

    monkeypatch.setattr(cache_module, "_remove_file", fail_first)

    result = cache.prune_startup_entries()

    assert result.ast_manifest_entries == 1
    assert first.exists()
    assert not second.exists()


def test_an_unremovable_payload_is_left_and_uncounted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = ASTCache(tmp_path / "caches")
    payload = cache.cache_dir / "old.pickle"
    payload.write_bytes(b"x")

    def over_budget(_payloads: Sequence[Path], _now: float) -> list[Path]:
        return [payload]

    def never_remove(_path: Path) -> bool:
        return False

    monkeypatch.setattr(cache_module, "payloads_over_budget", over_budget)
    monkeypatch.setattr(cache_module, "_remove_file", never_remove)

    result = cache.prune_over_budget_entries(now=time.time())

    assert result.ast_payload_entries == 0
    assert payload.exists()


def test_a_pruned_payload_without_a_manifest_counts_only_the_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ASTCache(tmp_path / "caches")
    payload = cache.cache_dir / "old.pickle"
    payload.write_bytes(b"x")

    def over_budget(_payloads: Sequence[Path], _now: float) -> list[Path]:
        return [payload]

    monkeypatch.setattr(cache_module, "payloads_over_budget", over_budget)

    result = cache.prune_over_budget_entries(now=time.time())

    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 0
    assert not payload.exists()


def test_a_stray_file_at_the_report_root_is_left_when_it_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "caches" / "analysis_reports"
    root.mkdir(parents=True)
    stray = root / "stray.pickle"
    stray.write_bytes(b"x")

    def never_remove(_path: Path) -> bool:
        return False

    monkeypatch.setattr(cache_module, "_remove_file", never_remove)

    cache = AnalysisReportCache(tmp_path / "caches")

    assert stray.exists()
    assert cache.drain_startup_pruned_entries() == 0


def test_a_foreign_generation_with_a_nested_directory_is_not_emptied(tmp_path: Path) -> None:
    root = tmp_path / "caches" / "analysis_reports"
    foreign = root / "v0-p0.0.1"
    nested = foreign / "nested"
    nested.mkdir(parents=True)
    _age(foreign, nested)

    cache = AnalysisReportCache(tmp_path / "caches")

    assert nested.exists()
    assert cache.drain_startup_pruned_entries() == 0


def test_the_manifest_verdict_memo_stays_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_LIMIT", 1)
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", True)
    first = _source(tmp_path, "first.sl")
    second = _source(tmp_path, "second.sl", "y := 2;")
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("first", report={"report": "first"}, files=[first]) is True
    assert cache.save("second", report={"report": "second"}, files=[second]) is True

    assert cache.load("first") is not None
    assert cache.load("second") is not None

    # The second proven manifest clears the memo before recording its verdict,
    # so the bound holds instead of growing with every target.
    assert len(cache._manifest_verdicts) == 1


@pytest.mark.parametrize("tamper", ["version", "key", "files", "not-a-mapping"])
def test_a_payload_that_disagrees_with_its_manifest_is_a_miss(tmp_path: Path, tamper: str) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    manifest = cache_module._load_manifest_payload(cache._manifest_path("key"), cache_key="key")
    assert manifest is not None
    payload: object
    if tamper == "version":
        payload = {
            "version": cache_module.ANALYSIS_REPORT_CACHE_VERSION - 1,
            "cache_key": "key",
            "report": {"report": False},
            "files": manifest,
        }
    elif tamper == "key":
        payload = {
            "version": cache_module.ANALYSIS_REPORT_CACHE_VERSION,
            "cache_key": "another-key",
            "report": {"report": False},
            "files": manifest,
        }
    elif tamper == "files":
        payload = {
            "version": cache_module.ANALYSIS_REPORT_CACHE_VERSION,
            "cache_key": "key",
            "report": {"report": False},
            "files": {str(source): (0, 0, "0" * 64)},
        }
    else:
        payload = [cache_module.ANALYSIS_REPORT_CACHE_VERSION, "key"]
    cache_module._save_pickle_payload(cache._path("key"), payload)

    assert cache.load("key") is None
