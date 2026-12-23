# pyright: reportPrivateUsage=false
"""Cache storage and manifest-identity edge branches for the shared-load seam."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache import classes as cache_classes


def _source(tmp_path: Path, name: str = "mod.sl") -> Path:
    source = tmp_path / name
    source.write_text("x := 1;", encoding="utf-8")
    return source


def test_regular_entry_reads_refuse_missing_paths_and_directories(tmp_path: Path) -> None:
    directory = tmp_path / "entry.pickle"
    directory.mkdir()

    assert cache_module._read_regular_entry(tmp_path / "missing.pickle", read_limit=100) is None
    assert cache_module._read_regular_entry(directory, read_limit=100) is None


def test_digest_errors_and_the_digest_memo_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "icf"
    directory.mkdir()
    real_iterdir = Path.iterdir

    def fail_directory(path: Path) -> Iterator[Path]:
        if path == directory:
            raise OSError("cannot list directory")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fail_directory)
    assert cache_module._source_digest(directory) is None

    source = _source(tmp_path)

    def fail_open(_path: Path, *_args: object, **_kwargs: object) -> object:
        raise OSError("cannot open file")

    monkeypatch.setattr(Path, "open", fail_open)
    assert cache_module._source_digest(source) is None

    monkeypatch.undo()
    monkeypatch.setattr(cache_module, "_SOURCE_DIGEST_MEMO_IS_SOUND", True)
    monkeypatch.setattr(cache_module, "_SOURCE_DIGEST_MEMO_LIMIT", 1)
    first = _source(tmp_path, "first.sl")
    second = _source(tmp_path, "second.sl")
    with cache_module._SOURCE_DIGEST_MEMO_LOCK:
        cache_module._SOURCE_DIGEST_MEMO.clear()
    try:
        assert cache_module._source_digest(first) is not None
        assert cache_module._source_digest(second) is not None
        assert len(cache_module._SOURCE_DIGEST_MEMO) == 1
    finally:
        with cache_module._SOURCE_DIGEST_MEMO_LOCK:
            cache_module._SOURCE_DIGEST_MEMO.clear()


def test_a_mismatched_status_and_a_malformed_entry_are_not_current(tmp_path: Path) -> None:
    source = _source(tmp_path)
    manifest = cache_module._snapshot_manifest([source])
    assert manifest is not None
    mtime_ns, size, digest = manifest[str(source)]

    assert (
        cache_module._matches_source_identity(
            source,
            (mtime_ns + 1, size, digest),
            status=source.stat(),
        )
        is False
    )
    assert cache_module._validate_manifest({str(source): [mtime_ns, size]}) is False


def test_manifest_identity_rejects_empty_and_non_mapping_values() -> None:
    assert cache_classes._manifest_identity({}) is None
    assert cache_classes._manifest_identity([]) is None


def test_manifest_current_and_load_decline_missing_artifacts(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache._manifest_is_current({}, memoize=True) is False

    assert cache.save("key", report={"report": True}, files=[source]) is True
    cache._path("key").unlink()

    assert cache.load("key") is None


def test_load_many_declines_malformed_and_empty_manifests(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True

    cache._manifest_path("key").write_bytes(b"not-a-signed-manifest")
    assert cache.load_many_if_current(["key"]) is None

    cache_module._save_manifest_payload(cache._manifest_path("key"), {}, cache_key="key")
    assert cache.load_many_if_current(["key"]) is None


def test_validate_rejects_a_payload_with_a_different_manifest_digest(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    payload = cache_module._as_mapping(cache_module._load_pickle_payload(cache._path("key")))
    assert payload is not None
    changed = dict(payload)
    changed["manifest_digest"] = "0" * 64

    assert cache.validate(changed) is False

    cache._manifest_path("key").unlink()
    assert cache.validate(payload) is False


@pytest.mark.parametrize(
    "cache_key",
    ["../escape", "/tmp/escape", "sub/key", "sub\\key", ".hidden", "", "clé", "key\nnext"],
)
def test_validate_rejects_malformed_or_non_ascii_cache_keys(tmp_path: Path, cache_key: str) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    payload = cache_module._as_mapping(cache_module._load_pickle_payload(cache._path("key")))
    assert payload is not None
    unsafe = dict(payload)
    unsafe["cache_key"] = cache_key

    assert cache.validate(unsafe) is False


@pytest.mark.parametrize(
    "manifest_digest",
    ["é" * 64, "0" * 63, "G" * 64, "0" * 64 + "0", "\x00" * 64],
)
def test_validate_rejects_malformed_or_non_ascii_manifest_digests(tmp_path: Path, manifest_digest: str) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    payload = cache_module._as_mapping(cache_module._load_pickle_payload(cache._path("key")))
    assert payload is not None
    unsafe = dict(payload)
    unsafe["manifest_digest"] = manifest_digest

    assert cache.validate(unsafe) is False


@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
def test_an_unresolvable_cache_directory_keeps_its_spelled_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[OSError] | type[RuntimeError],
) -> None:
    cache_dir = tmp_path / "loop"
    real_resolve = Path.resolve

    def unresolvable(path: Path, strict: bool = False) -> Path:
        if path == cache_dir.expanduser():
            raise error_type("cannot resolve cache directory")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert cache_module._normalize_cache_dir(cache_dir) == cache_dir.expanduser()
