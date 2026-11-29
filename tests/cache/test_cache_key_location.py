# pyright: reportPrivateUsage=false
"""The cache signing key belongs to one user and is never deleted on refusal.

The key decides what the cache trusts. A key at a path several accounts share
let one writer invalidate another's entries, and replacing an untrusted key
turned a planted file into a repair nobody asked for.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache.classes import ASTCache


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "mod.sl"
    source.write_text("x := 1;", encoding="utf-8")
    return source


def _skip_without_posix_permissions() -> None:
    if os.name != "posix":
        pytest.skip("POSIX permission bits do not exist here")
    getuid = getattr(os, "getuid", None)
    if getuid is not None and getuid() == 0:
        pytest.skip("the superuser ignores permission bits")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits do not exist here")
def test_a_planted_untrusted_key_is_refused_and_left_in_place(tmp_path: Path) -> None:
    source = _source(tmp_path)
    key_path = cache_module._pickle_hmac_key_path()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    key_path.chmod(0o644)
    planted = key_path.read_bytes()

    report_cache = AnalysisReportCache(tmp_path / "caches")
    assert report_cache.save("key", report={"report": True}, files=[source]) is False
    assert report_cache.load("key") is None

    ast_cache = ASTCache(tmp_path / "caches")
    with pytest.raises(OSError):
        ast_cache.save("key", project={"generation": 1}, files=[source])

    assert key_path.exists()
    assert key_path.read_bytes() == planted
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o644


def test_a_trusted_key_signs_and_verifies_a_new_entry(tmp_path: Path) -> None:
    source = _source(tmp_path)
    key_path = cache_module._pickle_hmac_key_path()
    assert not key_path.exists()

    cache = AnalysisReportCache(tmp_path / "caches")
    assert cache.save("key", report={"report": True}, files=[source]) is True

    assert key_path.exists()
    assert cache.load("key") is not None
    # Owner-only, inside a directory only this user can enter.
    if os.name == "posix":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(key_path.parent.stat().st_mode) == 0o700


def test_one_accounts_untrusted_key_does_not_block_another(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, "_current_user_token", lambda: "uid-a")
    first_key = cache_module._pickle_hmac_key_path()
    first_key.parent.mkdir(parents=True, exist_ok=True)
    first_key.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    first_key.chmod(0o644)

    monkeypatch.setattr(cache_module, "_current_user_token", lambda: "uid-b")
    second_key = cache_module._pickle_hmac_key_path()

    assert first_key != second_key
    assert second_key.is_relative_to(cache_module.cache_dir_location())
    assert cache_module._load_or_create_pickle_hmac_key() is not None
    assert first_key.read_bytes() == b"k" * cache_module._PICKLE_HMAC_SIZE


def test_an_unwritable_cache_directory_degrades_without_raising(tmp_path: Path) -> None:
    _skip_without_posix_permissions()
    source = _source(tmp_path)
    report_cache = AnalysisReportCache(tmp_path / "caches")
    assert report_cache.save("first", report={"report": True}, files=[source]) is True
    report_dir = report_cache.cache_dir
    report_dir.chmod(0o500)
    try:
        assert report_cache.save("second", report={"report": True}, files=[source]) is False
        assert report_cache.load("second") is None
        # A read of the entry that already exists still works.
        assert report_cache.load("first") is not None
    finally:
        report_dir.chmod(0o700)
