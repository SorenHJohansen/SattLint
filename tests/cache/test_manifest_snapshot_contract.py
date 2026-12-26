# pyright: reportPrivateUsage=false
"""Manifest proof, compact report payloads, and cache validity contracts."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import (
    AnalysisReportCache,
    compute_analysis_report_cache_key,
)
from sattlint.cache import classes as cache_classes
from sattlint.core.instrumentation import instrumentation_session
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import SourceSnapshot
from sattlint.project.cache import (
    ManifestSnapshotCache,
    run_with_analysis_report_cache,
    seed_manifest_snapshot_cache,
)


def _source(tmp_path: Path, text: str = "x := 1;") -> Path:
    source = tmp_path / "mod.sl"
    source.write_text(text, encoding="utf-8")
    return source


def _clear_digest_memo() -> None:
    with cache_module._SOURCE_DIGEST_MEMO_LOCK:
        cache_module._SOURCE_DIGEST_MEMO.clear()


def test_report_payload_is_compact_and_the_signed_manifest_is_minified(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True

    payload = cache_module._load_pickle_payload(cache._path("key"))
    payload_map = cache_module._as_mapping(payload)
    assert payload_map is not None
    assert "files" not in payload_map
    assert payload_map["cache_key"] == "key"
    assert payload_map["manifest_digest"] == cache_module.manifest_digest(
        cache_module._snapshot_manifest([source]) or {}
    )

    raw_manifest = cache._manifest_path("key").read_bytes()
    magic = cache_module._MANIFEST_CACHE_MAGIC
    assert raw_manifest.startswith(magic)
    _signature, separator, body = raw_manifest[len(magic) :].partition(b"\n")
    assert separator == b"\n"
    assert b"\n" not in body
    assert b", " not in body
    decoded = json.loads(body.decode("utf-8"))
    assert list(decoded) == ["cache_key", "files"]
    assert cache.load("key") is not None


def test_a_payload_with_another_manifest_digest_is_a_miss(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True

    payload = cache_module._as_mapping(cache_module._load_pickle_payload(cache._path("key")))
    assert payload is not None
    changed = dict(payload)
    changed["manifest_digest"] = "0" * 64
    cache_module._save_pickle_payload(cache._path("key"), changed)

    assert cache.load("key") is None


def test_manifest_stat_pass_skips_hashing_when_a_later_entry_moved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _source(tmp_path)
    second = tmp_path / "other.sl"
    second.write_text("y := 2;", encoding="utf-8")
    snapshot = cache_module.capture_manifest_snapshot([first, second])
    assert snapshot is not None
    second.write_text("changed contents", encoding="utf-8")

    digests: list[Path] = []
    real_digest = cache_module._source_digest

    def recording_digest(path: Path) -> str | None:
        digests.append(path)
        return real_digest(path)

    monkeypatch.setattr(cache_module, "_source_digest", recording_digest)

    assert cache_module._validate_manifest(snapshot.manifest) is False
    assert digests == []


def test_source_proofs_replace_rehashing_for_source_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    raw = source.read_bytes()
    status = source.stat()
    proof = SourceSnapshot(
        path=source,
        size=len(raw),
        mtime_ns=status.st_mtime_ns,
        ctime_ns=status.st_ctime_ns,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    directory = tmp_path / "assets"
    directory.mkdir()
    (directory / "one.txt").write_text("x", encoding="utf-8")

    digests: list[Path] = []
    real_digest = cache_module._source_digest

    def recording_digest(path: Path) -> str | None:
        digests.append(path)
        return real_digest(path)

    monkeypatch.setattr(cache_module, "_source_digest", recording_digest)
    snapshot = cache_module.capture_manifest_snapshot(
        [source, directory],
        source_proofs={source: proof},
    )

    assert snapshot is not None
    assert digests == [directory]
    assert snapshot.manifest[str(source)] == (proof.mtime_ns, proof.size, proof.sha256)


def test_posix_digest_memo_reuses_a_digest_until_a_status_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name != "posix":
        pytest.skip("the digest memo is POSIX-only")
    source = _source(tmp_path, "x := 1;")
    original = source.stat()
    manifest = cache_module._snapshot_manifest([source])
    assert manifest is not None
    _clear_digest_memo()
    monkeypatch.setattr(cache_module, "_SOURCE_DIGEST_MEMO_IS_SOUND", True)

    with instrumentation_session() as first_session:
        assert cache_module._validate_manifest(manifest) is True
    assert first_session.counters.files_hashed == 1

    with instrumentation_session() as second_session:
        assert cache_module._validate_manifest(manifest) is True
    assert second_session.counters.files_hashed == 0

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert source.stat().st_size == original.st_size
    assert source.stat().st_mtime_ns == original.st_mtime_ns
    if source.stat().st_ctime_ns == original.st_ctime_ns:  # pragma: no cover - coarse ctime
        pytest.skip("this filesystem does not record a distinct change instant")

    with instrumentation_session() as changed_session:
        assert cache_module._validate_manifest(manifest) is False
    assert changed_session.counters.files_hashed == 1


def test_windows_keeps_full_hashing_on_every_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path, "x := 1;")
    original = source.stat()
    manifest = cache_module._snapshot_manifest([source])
    assert manifest is not None
    _clear_digest_memo()
    monkeypatch.setattr(cache_module, "_SOURCE_DIGEST_MEMO_IS_SOUND", False)

    with instrumentation_session() as first_session:
        assert cache_module._validate_manifest(manifest) is True
    with instrumentation_session() as second_session:
        assert cache_module._validate_manifest(manifest) is True
    assert first_session.counters.files_hashed == 1
    assert second_session.counters.files_hashed == 1

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert cache_module._validate_manifest(manifest) is False


def test_manifest_snapshot_save_refuses_a_windows_invisible_same_size_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache_module, "_MANIFEST_SNAPSHOT_STATS_ARE_SOUND", False)
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", False)
    source = _source(tmp_path, "x := 1;")
    original = source.stat()
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert source.stat().st_size == original.st_size
    assert source.stat().st_mtime_ns == original.st_mtime_ns

    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": "old"}, files=[source], snapshot=snapshot) is False
    assert cache.load("key") is None


def test_load_many_groups_shared_manifests_and_preflights_before_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    for key in ("first", "second", "third"):
        assert cache.save(key, report={"report": key}, files=[source]) is True

    validations: list[object] = []
    real_validate = cache_module._validate_manifest

    def counting_validate(files: object) -> bool:
        validations.append(files)
        return real_validate(files)

    monkeypatch.setattr(cache_module, "_validate_manifest", counting_validate)
    loaded = cache.load_many_if_current(["first", "second"])
    assert loaded is not None
    assert validations == [cache_module._snapshot_manifest([source])]

    validations.clear()
    cache._path("third").unlink()
    assert cache.load_many_if_current(["first", "second", "third"]) is None
    assert validations == []


def test_loaded_manifest_snapshot_is_seeded_and_a_moved_proof_refuses_the_save(tmp_path: Path) -> None:
    source = _source(tmp_path, "x := 1;")
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
            analysis_manifest_snapshot=snapshot,
        )
    )
    snapshots = ManifestSnapshotCache()
    seed_manifest_snapshot_cache(graph, snapshots)
    source.write_text("y := 2;", encoding="utf-8")

    cache = AnalysisReportCache(tmp_path / "caches")
    key = compute_analysis_report_cache_key("project-key", "variables")
    report = run_with_analysis_report_cache(
        graph,
        report_cache=cache,
        analyzer_cache_key="variables",
        run_fn=lambda: {"report": "old"},
        compute_analysis_report_cache_key_fn=compute_analysis_report_cache_key,
        snapshot_cache=snapshots,
    )

    assert report == {"report": "old"}
    assert cache.load(key) is None


def test_manifest_snapshot_cache_captures_only_without_a_seeded_proof(tmp_path: Path) -> None:
    source = _source(tmp_path)
    snapshots = ManifestSnapshotCache()
    first = snapshots.snapshot_for([source])
    assert first is not None
    assert snapshots.snapshot_for([source]) is first
    source.write_text("y := 2;", encoding="utf-8")
    assert snapshots.snapshot_for([source]) is None


def test_manifest_snapshot_cache_rechecks_digest_when_stats_are_unsound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache_module, "_MANIFEST_SNAPSHOT_STATS_ARE_SOUND", False)
    source = _source(tmp_path, "x := 1;")
    original = source.stat()
    snapshots = ManifestSnapshotCache()
    assert snapshots.snapshot_for([source]) is not None

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))

    assert snapshots.snapshot_for([source]) is None


def test_manifest_snapshot_accessor_returns_the_loaded_proof(tmp_path: Path) -> None:
    source = _source(tmp_path)
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="key",
            analysis_manifest_files=frozenset({source}),
            analysis_manifest_snapshot=snapshot,
        )
    )
    from sattlint.project.cache import graph_analysis_manifest_snapshot  # noqa: PLC0415

    assert graph_analysis_manifest_snapshot(graph) is snapshot
    empty = ManifestSnapshotCache()
    seed_manifest_snapshot_cache(ProjectGraph(), empty)
    assert empty._snapshots == {}


def test_seeding_a_snapshot_without_manifest_files_records_nothing(tmp_path: Path) -> None:
    source = _source(tmp_path)
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="key",
            analysis_manifest_files=frozenset(),
            analysis_manifest_snapshot=snapshot,
        )
    )
    snapshots = ManifestSnapshotCache()

    seed_manifest_snapshot_cache(graph, snapshots)

    assert snapshots._snapshots == {}
