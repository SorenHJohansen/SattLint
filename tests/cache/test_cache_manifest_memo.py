# pyright: reportPrivateUsage=false
"""One run proves a shared manifest once, and startup does not read the family.

Every analyzer of a target sees the same file snapshot, and constructing a cache
runs on every invocation. Both used to pay a full digest verification for a
manifest that another part of the same run had already proven.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache import classes as cache_classes
from sattlint.cache.classes import ASTCache
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.cache import run_with_analysis_report_cache

_ANALYZERS = (
    "comment-code",
    "cyclomatic-complexity",
    "sfc",
    "variables",
    "datatype-fields",
    "moduletype-usage",
    "module-layout",
    "picture-display-paths",
    "icf",
    "dataflow",
    "same-cycle",
    "alarm-integrity",
    "library-contracts",
)


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    return source


def test_a_warm_run_validates_one_manifest_for_every_analyzer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
        )
    )
    cache = AnalysisReportCache(tmp_path / "caches")
    for index, analyzer in enumerate(_ANALYZERS):
        key = cache_module.compute_analysis_report_cache_key("project-key", analyzer)
        assert cache.save(key, report={"report": index}, files=[source]) is True

    validations: list[object] = []
    real_validate = cache_module._validate_manifest

    def counting_validate(files: object) -> bool:
        validations.append(files)
        return real_validate(files)

    monkeypatch.setattr(cache_module, "_validate_manifest", counting_validate)

    reports = [
        run_with_analysis_report_cache(
            graph,
            report_cache=cache,
            analyzer_cache_key=analyzer,
            run_fn=lambda: pytest.fail("a warm entry must not run its analyzer"),
            compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
        )
        for analyzer in _ANALYZERS
    ]

    assert reports == [{"report": index} for index in range(len(_ANALYZERS))]
    # Reusing one verdict for every analyzer needs a stat that moves on every
    # write. Only a platform whose status-change instant is not the creation
    # instant has one, so elsewhere every read proves the bytes again.
    expected_validations = 1 if os.name == "posix" else len(_ANALYZERS)
    assert len(validations) == expected_validations

    # An edit is still noticed: the memo only holds while the stats match.
    source.write_text("y := 2;", encoding="utf-8")
    assert cache.load(cache_module.compute_analysis_report_cache_key("project-key", "variables")) is None
    assert len(validations) == expected_validations + 1


def test_a_second_manifest_is_proven_separately(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _source(tmp_path)
    second = tmp_path / "other.sl"
    second.write_text("z := 3;", encoding="utf-8")
    cache = AnalysisReportCache(tmp_path / "caches")
    first_key = cache_module.compute_analysis_report_cache_key("project-key", "variables")
    second_key = cache_module.compute_analysis_report_cache_key("project-key", "icf")
    assert cache.save(first_key, report={"report": "first"}, files=[first]) is True
    assert cache.save(second_key, report={"report": "second"}, files=[first, second]) is True

    validations: list[object] = []
    real_validate = cache_module._validate_manifest

    def counting_validate(files: object) -> bool:
        validations.append(files)
        return real_validate(files)

    monkeypatch.setattr(cache_module, "_validate_manifest", counting_validate)

    assert cache.load(first_key) is not None
    assert cache.load(second_key) is not None
    assert cache.load(first_key) is not None

    # One verdict per manifest where the stats can see a write, otherwise one
    # per read.
    assert len(validations) == (2 if os.name == "posix" else 3)


def test_a_verdict_is_not_reused_where_a_status_change_is_invisible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A platform without a change instant must hash on every read.

    Where the status-change instant is the creation instant, a same-size edit
    with the modification instant put back leaves every recorded stat equal.
    Reusing the verdict there would serve the old report until an edit that
    changes the size or the modification instant.
    """
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", False)
    source = _source(tmp_path)
    original_stat = source.stat()
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": "old"}, files=[source]) is True
    payload = cache.load("key")
    assert payload is not None and cache.validate(payload) is True

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert source.stat().st_size == original_stat.st_size
    assert source.stat().st_mtime_ns == original_stat.st_mtime_ns

    assert cache.validate(payload) is False


def test_a_verdict_is_reused_where_a_status_change_is_observable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hash-per-read cost is paid only on the platform that needs it."""
    monkeypatch.setattr(cache_classes, "_MANIFEST_VERDICT_MEMO_IS_SOUND", True)
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": "old"}, files=[source]) is True

    validations: list[object] = []
    real_validate = cache_module._validate_manifest

    def counting_validate(files: object) -> bool:
        validations.append(files)
        return real_validate(files)

    monkeypatch.setattr(cache_module, "_validate_manifest", counting_validate)

    payload = cache.load("key")
    assert payload is not None
    assert cache.validate(payload) is True
    assert cache.validate(payload) is True
    assert len(validations) == 1


def test_a_memoized_verdict_does_not_survive_a_same_size_edit(tmp_path: Path) -> None:
    """The memo compares the change instant, not just size and modification time.

    A rewrite can keep the byte count and restore the exact modification
    instant; ``st_ctime_ns`` moves on every write and cannot be put back, so the
    second read still proves the bytes instead of trusting the memo.
    """
    source = _source(tmp_path)
    original = source.stat()
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    assert cache.load("key") is not None

    source.write_text("y := 2;", encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert source.stat().st_size == original.st_size
    assert source.stat().st_mtime_ns == original.st_mtime_ns
    if source.stat().st_ctime_ns == original.st_ctime_ns:  # pragma: no cover - coarse ctime
        pytest.skip("this filesystem does not record a distinct change instant")

    assert cache.load("key") is None


def test_ast_cache_construction_does_not_verify_every_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    for index in range(8):
        cache.save(f"key-{index}", project={"generation": index}, files=[source])

    reads: list[Path] = []
    real_load = cache_module._load_manifest_payload

    def counting_load(path: Path, *, cache_key: str) -> object:
        reads.append(path)
        return real_load(path, cache_key=cache_key)

    monkeypatch.setattr(cache_module, "_load_manifest_payload", counting_load)

    rebuilt = ASTCache(tmp_path / "caches")

    assert reads == []
    assert rebuilt.drain_startup_prune_result().ast_payload_entries == 0

    monkeypatch.setattr(cache_module, "_load_manifest_payload", real_load)
    # The keyed read still verifies the manifest fully.
    assert rebuilt.has_cache_artifact("key-0") is True
    assert rebuilt.load_validated("key-0") is not None


def test_ast_cache_construction_still_removes_a_payload_without_a_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    cache.save("key", project={"generation": 1}, files=[source])
    (cache.cache_dir / "orphan.pickle").write_bytes(b"junk")
    (cache.cache_dir / "stray.manifest.json").write_bytes(b"SATTLINT-MANIFEST-V2\n" + b"j" * 64 + b"\n{}")

    reads: list[Path] = []
    real_load = cache_module._load_manifest_payload

    def fail_load(path: Path, *, cache_key: str) -> object:
        reads.append(path)
        raise AssertionError("startup must not verify a manifest")

    monkeypatch.setattr(cache_module, "_load_manifest_payload", fail_load)

    rebuilt = ASTCache(tmp_path / "caches")

    assert reads == []
    result = rebuilt.drain_startup_prune_result()
    assert result.ast_payload_entries == 1
    assert result.ast_manifest_entries == 1

    monkeypatch.setattr(cache_module, "_load_manifest_payload", real_load)
    assert rebuilt.load_validated("key") is not None
