# pyright: reportPrivateUsage=false
"""The pre-parse AST guard refuses a graph built from older bytes.

The parser does not expose the per-file digests it read, so the loader captures
an instant before the parse and the AST cache compares file metadata against it
before writing. These tests cover the guard alone; the loader-level behaviour is
covered in ``tests/project/test_ast_cache_guard.py``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import cast

import pytest

from sattlint.cache import ASTCache
from sattlint.cache.classes import _manifest_touched_since


def _source(tmp_path: Path, text: str = "x := 1;") -> Path:
    source = tmp_path / "mod.sl"
    source.write_text(text, encoding="utf-8")
    return source


def test_a_save_without_the_guard_keeps_its_current_behavior(tmp_path: Path) -> None:
    source = _source(tmp_path, "x := 1;")
    cache = ASTCache(tmp_path / "caches")
    # The bytes move before the save and no pre-parse instant is supplied, so
    # the manifest is taken now and the entry is written, as before.
    source.write_text("y := 2;", encoding="utf-8")

    cache.save("key", project={"generation": 1}, files=[source])

    assert cache.has_cache_artifact("key") is True
    payload = cast("dict[str, object] | None", cache.load_validated("key"))
    assert payload is not None and payload["project"] == {"generation": 1}


def test_the_guard_writes_an_entry_when_no_manifest_file_moved(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    parse_started_ns = time.time_ns()

    cache.save("key", project={"generation": 1}, files=[source], reject_if_modified_since=parse_started_ns)

    assert cache.has_cache_artifact("key") is True


def test_the_guard_refuses_a_file_modified_after_the_parse_started(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    parse_started_ns = time.time_ns()
    # The parse is assumed to have read the older bytes; this edit lands after.
    os.utime(source, ns=(parse_started_ns + 1_000_000, parse_started_ns + 1_000_000))

    cache.save("key", project={"generation": 1}, files=[source], reject_if_modified_since=parse_started_ns)

    assert cache.has_payload("key") is False
    assert cache.has_manifest("key") is False
    assert cache.has_cache_artifact("key") is False


@pytest.mark.skipif(os.name != "posix", reason="the status-change instant is only usable on POSIX")
def test_the_guard_refuses_a_restored_modification_instant_through_the_status_change(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    # A filesystem may sample its timestamp clock a little behind
    # ``time.time_ns()``, so the threshold sits far enough back that the
    # status-change instant is unambiguously after it.
    parse_started_ns = time.time_ns() - 100_000_000
    before = parse_started_ns - 1_000_000_000
    # Put the modification instant back before the parse, but touching the
    # metadata moves the status-change instant, which the guard checks too.
    os.utime(source, ns=(before, before))
    info = source.lstat()
    assert info.st_mtime_ns < parse_started_ns
    assert info.st_ctime_ns >= parse_started_ns

    cache.save("key", project={"generation": 1}, files=[source], reject_if_modified_since=parse_started_ns)

    assert cache.has_cache_artifact("key") is False


def test_manifest_touched_since_treats_a_missing_entry_as_touched(tmp_path: Path) -> None:
    missing = tmp_path / "gone.sl"
    manifest = {str(missing): (0, 0, "digest")}

    assert _manifest_touched_since(manifest, time.time_ns()) is True


def test_manifest_touched_since_reads_every_entry(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    untouched = _source(first)
    moved = _source(second)
    parse_started_ns = time.time_ns()
    os.utime(moved, ns=(parse_started_ns + 1_000_000, parse_started_ns + 1_000_000))
    manifest = {str(untouched): (0, 0, "digest"), str(moved): (0, 0, "digest")}

    assert _manifest_touched_since(manifest, parse_started_ns) is True
