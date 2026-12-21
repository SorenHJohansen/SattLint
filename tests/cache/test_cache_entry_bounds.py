# pyright: reportPrivateUsage=false
"""Cache reads are bounded, refuse links, and never wait on a planted entry.

The cache directory is ordinary storage: anything that can write there can
plant a symlink, a FIFO, or a file too large to hold. A read must treat all of
them as a miss instead of allocating the file, following the link, or blocking
the process forever, including while the cache is constructed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache.classes import ASTCache


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    return source


def _sparse_entry(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(size)


def test_an_oversized_payload_is_a_miss_without_being_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = tmp_path / "huge.pickle"
    _sparse_entry(entry, cache_module.MAX_CACHE_ENTRY_BYTES + 1)
    assert entry.stat().st_size > cache_module.MAX_CACHE_ENTRY_BYTES

    def fail_read_bytes(self: Path) -> bytes:
        raise AssertionError("an oversized entry must not be read whole")

    def fail_read(_descriptor: int, _size: int) -> bytes:
        raise AssertionError("an oversized entry must not be read at all")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    monkeypatch.setattr(os, "read", fail_read)

    assert cache_module._load_pickle_payload(entry) is None
    assert cache_module._load_manifest_payload(entry, cache_key="key") is None


def test_a_payload_over_the_read_ceiling_is_refused_when_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "huge.pickle"
    monkeypatch.setattr(cache_module, "_load_or_create_pickle_hmac_key", lambda: b"k" * 32)
    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", 32)

    with pytest.raises(OSError, match="read ceiling"):
        cache_module._save_pickle_payload(target, {"data": "x" * 100})

    assert not target.exists()


def test_an_oversized_manifest_is_a_miss_without_being_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    cache.save("key", project={"generation": 1}, files=[source])
    manifest_path = cache.cache_dir / "key.manifest.json"
    _sparse_entry(manifest_path, cache_module.MAX_CACHE_ENTRY_BYTES + 1)

    def fail_read(_descriptor: int, _size: int) -> bytes:
        raise AssertionError("an oversized manifest must not be read")

    monkeypatch.setattr(os, "read", fail_read)

    assert cache.load_manifest("key") is None
    assert cache.load_validated("key") is None


@pytest.mark.skipif(os.name != "posix", reason="creating a symlink needs POSIX semantics")
def test_a_symlinked_payload_and_manifest_are_misses(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    cache.save("key", project={"generation": 1}, files=[source])
    payload_path = cache.cache_dir / "key.pickle"
    manifest_path = cache.cache_dir / "key.manifest.json"
    outside_payload = tmp_path / "outside.pickle"
    outside_manifest = tmp_path / "outside.manifest.json"
    payload_path.replace(outside_payload)
    manifest_path.replace(outside_manifest)

    payload_path.symlink_to(outside_payload)
    manifest_path.symlink_to(outside_manifest)

    assert cache.load("key") is None
    assert cache.load_manifest("key") is None
    assert cache.load_validated("key") is None
    # The link target keeps its bytes: a read never reaches it.
    assert outside_payload.exists()
    assert outside_manifest.exists()


@pytest.mark.skipif(os.name != "posix", reason="FIFOs need POSIX semantics")
def test_a_fifo_entry_is_a_miss_and_never_blocks(tmp_path: Path) -> None:
    """A FIFO has no writer, so an unbounded read would never return.

    The check runs in a subprocess: if the reader ever blocks, the test times
    out instead of hanging the suite, and the process proves construction is
    safe too because a FIFO in the family must not stop startup.
    """
    cache_dir = tmp_path / "caches"
    cache_dir.mkdir()
    planted_payload = cache_dir / "planted.pickle"
    planted_manifest = cache_dir / "planted.manifest.json"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("FIFOs need POSIX semantics")
    mkfifo(planted_payload)
    mkfifo(planted_manifest)

    read_key = cache_dir / "key.pickle"
    read_manifest = cache_dir / "key.manifest.json"

    script = f"""
import os
from pathlib import Path

from sattlint.cache.classes import ASTCache

cache_dir = Path({str(cache_dir)!r})
cache = ASTCache(cache_dir)
os.mkfifo(cache_dir / "key.pickle")
os.mkfifo(cache_dir / "key.manifest.json")
assert cache.load("key") is None
assert cache.load_manifest("key") is None
assert cache.load_validated("key") is None
print("no-block")
"""

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "no-block" in result.stdout
    # The startup prune refused the planted pair instead of hanging on it, and
    # the reads that follow left the entries alone.
    assert not planted_payload.exists()
    assert not planted_manifest.exists()
    assert read_key.exists() and read_manifest.exists()


def test_the_report_cache_validates_its_manifest_before_unpickling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True

    def fail_unpickle(_path: Path) -> object:
        raise AssertionError("a stale report must not be unpickled")

    monkeypatch.setattr(cache_module, "_load_pickle_payload", fail_unpickle)
    source.write_text("changed contents", encoding="utf-8")

    assert cache.load("key") is None


def test_a_report_payload_without_its_manifest_is_a_miss(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True
    cache._manifest_path("key").unlink()

    assert cache.load("key") is None


def test_a_report_payload_whose_manifest_write_failed_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The payload and manifest are a pair; one replaced alone is not trusted."""
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": "old"}, files=[source]) is True

    source.write_text("changed contents", encoding="utf-8")

    def fail_manifest_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cache_module, "_save_manifest_payload", fail_manifest_write)

    assert cache.save("key", report={"report": "new"}, files=[source]) is False
    # The payload moved but the snapshot that proves it did not, so the pair is
    # not trusted.
    assert cache.load("key") is None
