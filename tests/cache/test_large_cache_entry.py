# pyright: reportPrivateUsage=false
"""Large cache payloads round-trip and save boundaries stay explicit.

The cache entry ceiling must cover the default project source budget, and a
valid payload above the old 64 MiB ceiling must persist through save, manifest
validation, signature verification, and the restricted unpickler. Oversized
writes are refused before touching a previous valid entry.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache.classes import ASTCache
from sattlint.config.analysis import DEFAULT_PROJECT_BYTE_LIMIT

_OLD_CEILING_BYTES = 64 * 1024 * 1024


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    return source


def _payload_map(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    result: dict[str, object] = {}
    for key, item in cast(dict[object, object], value).items():
        assert isinstance(key, str)
        result[key] = item
    return result


def test_the_cache_entry_ceiling_covers_the_default_project_budget() -> None:
    assert cache_module.MAX_CACHE_ENTRY_BYTES >= DEFAULT_PROJECT_BYTE_LIMIT
    assert cache_module.MAX_CACHE_ENTRY_BYTES > _OLD_CEILING_BYTES


def test_the_exact_envelope_boundary_saves_and_one_byte_over_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"version": 1, "blob": "boundary"}
    probe = tmp_path / "probe.pickle"
    cache_module._save_pickle_payload(probe, payload)
    exact_size = probe.stat().st_size
    assert exact_size > 0
    probe.unlink()

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", exact_size)
    exact = tmp_path / "exact.pickle"
    cache_module._save_pickle_payload(exact, payload)
    assert exact.stat().st_size == exact_size
    assert _payload_map(cache_module._load_pickle_payload(exact)) == payload

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", exact_size - 1)
    over = tmp_path / "over.pickle"
    with pytest.raises(OSError, match="read ceiling"):
        cache_module._save_pickle_payload(over, payload)
    assert not over.exists()


def test_an_oversized_ast_save_keeps_the_previous_entry_and_writes_no_temp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    cache.save("key", project={"generation": 1}, files=[source])
    payload_path = cache.cache_dir / "key.pickle"
    manifest_path = cache.cache_dir / "key.manifest.json"
    old_payload = payload_path.read_bytes()
    old_manifest = manifest_path.read_bytes()
    original_limit = cache_module.MAX_CACHE_ENTRY_BYTES

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", 32)
    with pytest.raises(OSError, match="read ceiling"):
        cache.save("key", project={"generation": 2, "blob": "x" * 200}, files=[source])

    assert payload_path.read_bytes() == old_payload
    assert manifest_path.read_bytes() == old_manifest
    assert list(cache.cache_dir.glob("*.tmp")) == []

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", original_limit)
    loaded = _payload_map(cache.load_validated("key"))
    assert _payload_map(loaded["project"]) == {"generation": 1}


def test_an_oversized_report_save_returns_false_and_keeps_the_previous_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": "old"}, files=[source]) is True
    payload_path = cache._path("key")
    manifest_path = cache._manifest_path("key")
    old_payload = payload_path.read_bytes()
    old_manifest = manifest_path.read_bytes()
    original_limit = cache_module.MAX_CACHE_ENTRY_BYTES

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", 32)
    assert cache.save("key", report={"report": "new", "blob": "x" * 200}, files=[source]) is False

    assert payload_path.read_bytes() == old_payload
    assert manifest_path.read_bytes() == old_manifest
    assert list(cache.cache_dir.glob("*.tmp")) == []

    monkeypatch.setattr(cache_module, "MAX_CACHE_ENTRY_BYTES", original_limit)
    loaded = _payload_map(cache.load("key"))
    assert loaded["report"] == {"report": "old"}


def test_a_real_payload_larger_than_the_old_64_mib_ceiling_round_trips(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    large_blob = b"x" * (65 * 1024 * 1024)
    cache.save("large", project={"generation": 1, "blob": large_blob}, files=[source])

    payload_path = cache.cache_dir / "large.pickle"
    assert payload_path.stat().st_size > _OLD_CEILING_BYTES
    assert payload_path.stat().st_size <= cache_module.MAX_CACHE_ENTRY_BYTES

    loaded = _payload_map(cache.load_validated("large"))
    restored = _payload_map(loaded["project"])
    restored_blob = cast(bytes, restored["blob"])
    assert isinstance(restored_blob, bytes)
    assert len(restored_blob) == len(large_blob)
    assert restored_blob == large_blob
    assert cache.manifest_paths("large") == {source}
