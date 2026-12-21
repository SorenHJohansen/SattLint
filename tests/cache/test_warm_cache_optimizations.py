# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Warm-cache proof reuse, batch probing, and metadata write avoidance."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache, ManifestSnapshot, manifest_snapshot_still_current
from sattlint.cache import classes as cache_classes
from sattlint.cache.classes import ASTCache
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.cache import ManifestSnapshotCache, run_with_analysis_report_cache


def _source(tmp_path: Path, text: str = "x := 1;") -> Path:
    source = tmp_path / "mod.sl"
    source.write_text(text, encoding="utf-8")
    return source


def test_load_many_checks_every_entry_before_unpickling_any(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("first", report={"report": "first"}, files=[source]) is True
    assert cache.save("second", report={"report": "second"}, files=[source]) is True

    unpickled: list[Path] = []
    real_load = cache_module._load_pickle_payload

    def counting_load(path: Path) -> object | None:
        unpickled.append(path)
        return real_load(path)

    monkeypatch.setattr(cache_module, "_load_pickle_payload", counting_load)

    assert cache.load_many_if_current([]) == {}

    loaded = cache.load_many_if_current(["first", "second"])
    assert loaded is not None
    assert isinstance(loaded["first"], dict) and loaded["first"]["report"] == {"report": "first"}
    assert isinstance(loaded["second"], dict) and loaded["second"]["report"] == {"report": "second"}
    assert len(unpickled) == 2

    # A missing sibling must decline before any payload is deserialized, even
    # though the first entry is still current.
    cache._manifest_path("second").unlink()
    unpickled.clear()
    assert cache.load_many_if_current(["first", "second"]) is None
    assert unpickled == []

    # An unreadable payload path is also refused at the cheap availability pass.
    cache.clear("first")
    cache.clear("second")
    assert cache.save("first", report={"report": "first"}, files=[source]) is True
    assert cache.save("second", report={"report": "second"}, files=[source]) is True
    cache._path("second").unlink()
    unpickled.clear()
    assert cache.load_many_if_current(["first", "second"]) is None
    assert unpickled == []


def test_load_many_declines_when_a_validated_payload_becomes_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("first", report={"report": "first"}, files=[source]) is True
    monkeypatch.setattr(cache, "_load_validated_payload", lambda _key, _manifest: None)

    assert cache.load_many_if_current(["first"]) is None


def test_regular_cache_entry_availability_rejects_directories_and_links(tmp_path: Path) -> None:
    directory = tmp_path / "entry.pickle"
    directory.mkdir()

    assert cache_module._regular_cache_entry_is_available(directory) is False


def test_manifest_snapshot_is_stale_when_its_stats_do_not_match_the_manifest(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path)
    manifest = cache_module._snapshot_manifest([source])
    assert manifest is not None
    snapshot = ManifestSnapshot(manifest=manifest, stats=())

    assert manifest_snapshot_still_current(snapshot) is False


def test_a_captured_snapshot_saves_without_hashing_the_files_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", True)
    monkeypatch.setattr(cache_module, "_MANIFEST_SNAPSHOT_STATS_ARE_SOUND", True)
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None

    real_validate = cache_module._validate_manifest

    def fail_validate(_files: object) -> bool:
        raise AssertionError("an unchanged captured snapshot must not hash again")

    monkeypatch.setattr(cache_module, "_validate_manifest", fail_validate)

    assert cache.save("key", report={"report": True}, files=[source], snapshot=snapshot) is True
    monkeypatch.setattr(cache_module, "_validate_manifest", real_validate)
    loaded = cache.load("key")
    assert loaded is not None
    assert isinstance(loaded, dict) and loaded["report"] == {"report": True}


def test_a_captured_snapshot_refuses_a_same_size_edit_with_a_restored_mtime(tmp_path: Path) -> None:
    source = _source(tmp_path)
    original = source.stat()
    cache = AnalysisReportCache(tmp_path / "caches")
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None

    source.write_text("y := 2;", encoding="utf-8")
    assert source.stat().st_size == original.st_size
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    if source.stat().st_ctime_ns == original.st_ctime_ns:  # pragma: no cover - coarse ctime
        pytest.skip("this filesystem does not record a distinct change instant")

    assert cache.save("key", report={"report": "old"}, files=[source], snapshot=snapshot) is False
    assert cache.load("key") is None


def test_a_captured_snapshot_falls_back_to_hashing_where_status_change_is_invisible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", False)
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None

    validations: list[object] = []
    real_validate = cache_module._validate_manifest

    def counting_validate(files: object) -> bool:
        validations.append(files)
        return real_validate(files)

    monkeypatch.setattr(cache_module, "_validate_manifest", counting_validate)
    assert cache.save("key", report={"report": "old"}, files=[source], snapshot=snapshot) is True
    assert len(validations) == 1


def test_a_target_snapshot_cache_recaptures_only_after_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    snapshots = ManifestSnapshotCache()
    captures = 0
    real_capture = cache_module.capture_manifest_snapshot

    def counting_capture(files: Iterable[Path]) -> ManifestSnapshot | None:
        nonlocal captures
        captures += 1
        return real_capture(files)

    monkeypatch.setattr(cache_module, "capture_manifest_snapshot", counting_capture)

    first = snapshots.snapshot_for([source])
    second = snapshots.snapshot_for([source])

    assert first is not None
    assert second is first
    assert captures == 1

    # Once the proof moves during the target, later saves receive no snapshot
    # instead of blessing the older graph with the newer bytes. The size change
    # makes the proof move even on filesystems with coarse modification stamps.
    source.write_text("changed := 2;", encoding="utf-8")
    assert snapshots.snapshot_for([source]) is None
    assert captures == 1


def test_one_target_hashes_its_manifest_once_for_every_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", True)
    monkeypatch.setattr(cache_module, "_MANIFEST_SNAPSHOT_STATS_ARE_SOUND", True)
    source = _source(tmp_path)
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
        )
    )
    cache = AnalysisReportCache(tmp_path / "caches")
    snapshots = ManifestSnapshotCache()
    captures = 0
    real_capture = cache_module.capture_manifest_snapshot

    def counting_capture(files: Iterable[Path]) -> ManifestSnapshot | None:
        nonlocal captures
        captures += 1
        return real_capture(files)

    monkeypatch.setattr(cache_module, "capture_manifest_snapshot", counting_capture)
    real_validate = cache_module._validate_manifest
    monkeypatch.setattr(
        cache_module,
        "_validate_manifest",
        lambda _files: (_ for _ in ()).throw(AssertionError("a proven snapshot must not hash again")),
    )

    for analyzer in ("variables", "datatype-fields"):
        report = run_with_analysis_report_cache(
            graph,
            report_cache=cache,
            analyzer_cache_key=analyzer,
            run_fn=lambda analyzer=analyzer: {"report": analyzer},
            compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
            snapshot_cache=snapshots,
        )
        assert report == {"report": analyzer}

    assert captures == 1
    monkeypatch.setattr(cache_module, "_validate_manifest", real_validate)
    assert cache.load(cache_module.compute_analysis_report_cache_key("project-key", "variables")) is not None
    assert cache.load(cache_module.compute_analysis_report_cache_key("project-key", "datatype-fields")) is not None


def test_save_if_changed_skips_an_unchanged_metadata_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    writes = 0
    real_save = cache_module._save_pickle_payload

    def counting_save(path: Path, payload: object) -> None:
        nonlocal writes
        writes += 1
        real_save(path, payload)

    monkeypatch.setattr(cache_module, "_save_pickle_payload", counting_save)

    assert cache.save_if_changed("meta", report={"value": 1}, files=[source], presented=True) is True
    assert writes == 1
    assert cache.save_if_changed("meta", report={"value": 1}, files=[source], presented=True) is True
    assert writes == 1

    # A changed value or a changed presentation flag is written again.
    assert cache.save_if_changed("meta", report={"value": 2}, files=[source], presented=True) is True
    assert writes == 2
    assert cache.save_if_changed("meta", report={"value": 2}, files=[source], presented=False) is True
    assert writes == 3


def test_an_ast_cache_manifest_paths_reads_the_validated_manifest_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    cache.save("key", project={"generation": 1}, files=[source])

    reads = 0
    real_load = cache_module._load_manifest_payload

    def counting_load(path: Path, *, cache_key: str) -> object:
        nonlocal reads
        reads += 1
        return real_load(path, cache_key=cache_key)

    monkeypatch.setattr(cache_module, "_load_manifest_payload", counting_load)

    assert cache.load_validated("key") is not None
    assert cache.manifest_paths("key") == frozenset({source})
    assert reads == 1
    cache.clear("key")
    assert cache._verified_manifest is None
