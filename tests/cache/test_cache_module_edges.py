# pyright: reportPrivateUsage=false
"""Storage failures around a cache entry degrade to a miss, never an error.

Each test drives one failing boundary an ordinary cache directory can present:
an entry that cannot be opened, a descriptor that changed after the first
check, a truncated read, a signing key a run must not create, and manifest
fields a later build may write differently. The assertion is always the
observed verdict, so a failure branch is proven by its result rather than by
execution.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from sattlint import cache as cache_module

# Captured before the cache-isolation fixture replaces them, so the platform
# default path logic can be exercised directly.
_REAL_CACHE_DIR_LOCATION = cache_module.cache_dir_location
_REAL_GET_CACHE_DIR = cache_module.get_cache_dir


def _source(tmp_path: Path, text: str = "x := 1;") -> Path:
    source = tmp_path / "mod.sl"
    source.write_text(text, encoding="utf-8")
    return source


def _signed(path: Path, *, magic: bytes, body: bytes) -> None:
    """Write *body* inside a correctly signed envelope for the current key."""
    key = cache_module._load_or_create_pickle_hmac_key()
    assert key is not None
    signature = hmac.new(key, body, hashlib.sha256).hexdigest().encode("ascii")
    path.write_bytes(magic + signature + b"\n" + body)


def test_an_entry_that_cannot_be_opened_is_a_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = tmp_path / "entry.pickle"
    entry.write_bytes(b"payload")
    real_open = os.open

    def deny_one(path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if Path(path) == entry:
            raise PermissionError("entry cannot be opened")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache_module.os, "open", deny_one)

    assert cache_module._read_regular_entry(entry, read_limit=7) is None


def test_an_entry_swapped_for_a_larger_one_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first check sees one inode; the opened descriptor must be rechecked."""
    entry = tmp_path / "entry.pickle"
    entry.write_bytes(b"tiny")
    replacement = tmp_path / "replacement.pickle"
    replacement.write_bytes(b"x" * 100)
    real_open = os.open

    def open_replacement(
        path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if Path(path) == entry:
            return real_open(replacement, flags, mode, dir_fd=dir_fd)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache_module.os, "open", open_replacement)

    assert cache_module._read_regular_entry(entry, read_limit=200, size_limit=8) is None


def test_a_truncated_whole_entry_read_is_a_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = tmp_path / "entry.pickle"
    entry.write_bytes(b"abcdef")
    calls = 0
    real_read = os.read

    def short_read(descriptor: int, size: int) -> bytes:
        nonlocal calls
        if descriptor <= 2:  # stdio belongs to the test runner's capture
            return real_read(descriptor, size)
        calls += 1
        return b"abc" if calls == 1 else b""

    monkeypatch.setattr(cache_module.os, "read", short_read)

    assert (
        cache_module._read_regular_entry(
            entry,
            read_limit=cache_module.MAX_CACHE_ENTRY_BYTES,
            size_limit=cache_module.MAX_CACHE_ENTRY_BYTES,
        )
        is None
    )


def test_an_entry_whose_descriptor_cannot_be_inspected_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = tmp_path / "entry.pickle"
    entry.write_bytes(b"payload")
    real_open = os.open
    real_fstat = os.fstat
    opened: list[int] = []

    def tracking_open(path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if Path(path) == entry:
            opened.append(descriptor)
        return descriptor

    def fail_fstat(descriptor: int) -> os.stat_result:
        if descriptor in opened:
            raise OSError("descriptor cannot be inspected")
        return real_fstat(descriptor)

    monkeypatch.setattr(cache_module.os, "open", tracking_open)
    monkeypatch.setattr(cache_module.os, "fstat", fail_fstat)

    assert cache_module._read_regular_entry(entry, read_limit=7) is None


def test_a_source_that_cannot_be_read_has_no_digest(tmp_path: Path) -> None:
    assert cache_module._source_digest(tmp_path / "missing.sl") is None


def test_a_directory_digest_tracks_its_entry_names(tmp_path: Path) -> None:
    directory = tmp_path / "icf"
    directory.mkdir()
    (directory / "one.icf").write_text("one", encoding="utf-8")
    before = cache_module._source_digest(directory)
    assert before is not None

    (directory / "two.icf").write_text("two", encoding="utf-8")

    assert cache_module._source_digest(directory) != before


def test_a_snapshot_without_a_digest_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(tmp_path)

    def unreadable_source(_path: Path) -> str | None:
        return None

    monkeypatch.setattr(cache_module, "_source_digest", unreadable_source)

    assert cache_module.snapshot_manifest([source]) is None


@pytest.mark.parametrize("value", [[], [1, 2], [1, 2, 3, 4], "abc", b"abc", None])
def test_a_manifest_revision_must_be_three_values(value: object) -> None:
    assert cache_module._manifest_entry(value) is None


@pytest.mark.parametrize(
    "value",
    [
        [True, 3, "d"],  # a JSON flag is not a timestamp
        [1, False, "c"],  # a JSON flag is not a size
        [1, 3, 5],  # a digest is text
    ],
)
def test_a_manifest_revision_needs_typed_fields(value: list[object]) -> None:
    assert cache_module._manifest_entry(value) is None


@pytest.mark.parametrize(
    "loaded",
    [
        [],
        {"cache_key": 1, "files": {}},
        {"cache_key": "key"},
        {"cache_key": "key", "files": {"p": [1, 2]}},
    ],
)
def test_a_manifest_document_with_a_bad_body_is_refused(loaded: object) -> None:
    assert cache_module._manifest_document(loaded) is None


def test_a_signed_manifest_whose_body_is_not_json_is_a_miss(tmp_path: Path) -> None:
    manifest_path = tmp_path / "entry.manifest.json"
    _signed(manifest_path, magic=cache_module._MANIFEST_CACHE_MAGIC, body=b"{not json")

    assert cache_module._load_manifest_payload(manifest_path, cache_key="key") is None


@pytest.mark.parametrize("files", [None, [], {}, "text"])
def test_an_empty_or_non_mapping_manifest_is_not_valid(files: object) -> None:
    assert cache_module._validate_manifest(files) is False


def test_a_payload_without_the_signed_magic_is_a_miss(tmp_path: Path) -> None:
    payload_path = tmp_path / "entry.pickle"
    payload_path.write_bytes(b"not a sattlint payload")

    assert cache_module._load_pickle_payload(payload_path) is None


def test_a_payload_signed_by_another_key_is_a_miss(tmp_path: Path) -> None:
    key = cache_module._load_or_create_pickle_hmac_key()
    assert key is not None
    payload_path = tmp_path / "entry.pickle"
    signature = b"0" * cache_module._SIGNATURE_HEX_LENGTH
    payload_path.write_bytes(cache_module._PICKLE_CACHE_MAGIC + signature + b"\n" + b"body")

    assert cache_module._load_pickle_payload(payload_path) is None


def test_a_key_location_under_a_file_refuses_caching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    key_path = blocker / "signing" / "uid" / ".sattlint-cache-key"
    monkeypatch.setattr(cache_module, "_pickle_hmac_key_path", lambda: key_path)

    assert cache_module._load_or_create_pickle_hmac_key() is None


def test_a_key_created_after_the_presence_check_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another writer can create the key between the lstat and the exclusive open."""
    key_path = cache_module._pickle_hmac_key_path()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    stored = b"k" * cache_module._PICKLE_HMAC_SIZE
    key_path.write_bytes(stored)
    key_path.chmod(0o600)
    real_read = cache_module._read_pickle_hmac_key
    reads = 0

    def miss_once(path: Path) -> bytes | None:
        nonlocal reads
        reads += 1
        return None if reads == 1 else real_read(path)

    monkeypatch.setattr(cache_module, "_read_pickle_hmac_key", miss_once)

    def no_entry(_path: Path) -> bool:
        return False

    monkeypatch.setattr(cache_module, "_directory_entry_exists", no_entry)

    assert cache_module._load_or_create_pickle_hmac_key() == stored
    assert reads == 2


def test_a_key_that_cannot_be_opened_for_writing_refuses_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = cache_module._pickle_hmac_key_path()
    real_open = os.open

    def deny_key(path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if Path(path) == key_path:
            raise OSError("key cannot be created")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache_module.os, "open", deny_key)

    assert cache_module._load_or_create_pickle_hmac_key() is None
    assert not key_path.exists()


def test_a_key_write_that_fails_the_flush_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key_path = cache_module._pickle_hmac_key_path()

    def fail_fsync(_descriptor: int) -> None:
        raise OSError("flush failed")

    monkeypatch.setattr(cache_module.os, "fsync", fail_fsync)

    assert cache_module._load_or_create_pickle_hmac_key() is None
    # A half-written key must not be left for the next read to trust.
    assert not key_path.exists()


def test_a_directory_never_describes_a_trusted_key(tmp_path: Path) -> None:
    assert cache_module._key_file_is_trusted(tmp_path.stat()) is False


def test_a_key_file_of_the_wrong_size_is_not_trusted(tmp_path: Path) -> None:
    short_key = tmp_path / "short.key"
    short_key.write_bytes(b"k" * (cache_module._PICKLE_HMAC_SIZE - 1))
    short_key.chmod(0o600)

    assert cache_module._key_file_is_trusted(short_key.stat()) is False


def test_a_platform_without_user_ids_trusts_a_regular_owner_only_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows reports no useful owner, so only existence and shape apply."""
    key = tmp_path / "key"
    key.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    key.chmod(0o600)
    monkeypatch.setattr(os, "getuid", None, raising=False)

    assert cache_module._key_file_is_trusted(key.stat()) is True


def test_a_key_that_cannot_be_opened_is_not_trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key_path = tmp_path / "key"
    key_path.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    key_path.chmod(0o600)
    real_open = os.open

    def deny_key(path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if Path(path) == key_path:
            raise OSError("key cannot be opened")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(cache_module.os, "open", deny_key)

    assert cache_module._read_pickle_hmac_key(key_path) is None


def test_a_key_whose_descriptor_cannot_be_inspected_is_not_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = tmp_path / "key"
    key_path.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    key_path.chmod(0o600)
    real_open = os.open
    real_fstat = os.fstat
    opened: list[int] = []

    def tracking_open(path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
        if Path(path) == key_path:
            opened.append(descriptor)
        return descriptor

    def fail_fstat(descriptor: int) -> os.stat_result:
        if descriptor in opened:
            raise OSError("descriptor cannot be inspected")
        return real_fstat(descriptor)

    monkeypatch.setattr(cache_module.os, "open", tracking_open)
    monkeypatch.setattr(cache_module.os, "fstat", fail_fstat)

    assert cache_module._read_pickle_hmac_key(key_path) is None


def test_a_key_shorter_than_recorded_is_not_trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A short read of a file that reports the right size is still refused."""
    key_path = tmp_path / "key"
    key_path.write_bytes(b"k" * cache_module._PICKLE_HMAC_SIZE)
    key_path.chmod(0o600)
    real_read = os.read

    def short_read(descriptor: int, size: int) -> bytes:
        if descriptor <= 2:  # stdio belongs to the test runner's capture
            return real_read(descriptor, size)
        return b"short"

    monkeypatch.setattr(cache_module.os, "read", short_read)

    assert cache_module._read_pickle_hmac_key(key_path) is None


def test_a_signature_that_is_not_ascii_is_not_an_envelope() -> None:
    magic = cache_module._PICKLE_CACHE_MAGIC
    payload = magic + b"\xff" * cache_module._SIGNATURE_HEX_LENGTH + b"\nbody"

    assert cache_module._read_signed_envelope(payload, magic) == (None, b"")


def test_saving_a_manifest_without_a_signing_key_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, "_load_or_create_pickle_hmac_key", lambda: None)
    manifest_path = tmp_path / "entry.manifest.json"

    with pytest.raises(OSError, match="signing key"):
        cache_module._save_manifest_payload(manifest_path, {}, cache_key="key")

    assert not manifest_path.exists()


def test_a_failed_manifest_replace_leaves_no_partial_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cache_module._load_or_create_pickle_hmac_key() is not None
    manifest_path = tmp_path / "entry.manifest.json"

    def fail_replace(_source: object, _destination: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(cache_module.os, "replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        cache_module._save_manifest_payload(manifest_path, {}, cache_key="key")

    assert not manifest_path.exists()
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.parametrize(
    ("use_appdata", "expected"),
    [
        (True, Path("roaming")),
        (False, Path("home") / "AppData" / "Roaming"),
    ],
)
def test_the_windows_cache_location_uses_appdata_or_the_home_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_appdata: bool, expected: Path
) -> None:
    monkeypatch.setattr(cache_module, "cache_dir_location", _REAL_CACHE_DIR_LOCATION)
    # Patch only the module's view of the platform name: the real ``os.name``
    # decides both path flavours and the test runner's file handling.
    monkeypatch.setattr(cache_module, "os", SimpleNamespace(name="nt"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    if use_appdata:
        monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    else:
        monkeypatch.delenv("APPDATA", raising=False)

    assert cache_module.cache_dir_location() == tmp_path / expected / "sattlint" / "cache"


def test_get_cache_dir_creates_the_resolved_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, "get_cache_dir", _REAL_GET_CACHE_DIR)
    cache_dir = tmp_path / "nested" / "cache"
    monkeypatch.setattr(cache_module, "cache_dir_location", lambda: cache_dir)

    assert cache_module.get_cache_dir() == cache_dir
    assert cache_dir.is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700


def test_get_cache_dir_skips_posix_chmod_off_posix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_module, "get_cache_dir", _REAL_GET_CACHE_DIR)
    cache_dir = tmp_path / "nested" / "cache"
    monkeypatch.setattr(cache_module, "cache_dir_location", lambda: cache_dir)
    monkeypatch.setattr(cache_module, "os", SimpleNamespace(name="nt"))

    assert cache_module.get_cache_dir() == cache_dir
    assert cache_dir.is_dir()


def test_an_unresolvable_cache_directory_is_used_as_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_resolve(_self: Path, *_args: object, **_kwargs: object) -> Path:
        raise OSError("resolution loop")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    cache_dir = Path("~/sattlint-cache")

    assert cache_module._normalize_cache_dir(cache_dir) == cache_dir.expanduser()


def test_a_path_that_cannot_be_expanded_stays_as_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_expand(_self: Path) -> Path:
        raise RuntimeError("no home directory")

    monkeypatch.setattr(Path, "expanduser", fail_expand)

    assert cache_module._canonical_cache_path("  ~unresolvable  ") == "~unresolvable"


def test_a_path_value_is_canonicalized_to_text() -> None:
    assert cache_module._canonical_cache_value(Path("/tmp/example")) == str(Path("/tmp/example"))


def test_a_mapping_value_canonicalizes_its_keys_and_values() -> None:
    assert cache_module._canonical_cache_value({"1": Path("/tmp/example")}) == {"1": str(Path("/tmp/example"))}


def test_a_mapping_with_a_non_string_key_falls_back_to_its_repr() -> None:
    # Config never supplies such a key, but this shape must keep its stable
    # encoding rather than silently change the cache key.
    assert cache_module._canonical_cache_value({1: "first"}) == "{1: 'first'}"


def test_an_ordered_collection_keeps_its_order() -> None:
    assert cache_module._canonical_cache_value([Path("/b"), Path("/a")]) == [str(Path("/b")), str(Path("/a"))]


def test_an_unordered_collection_is_sorted_for_a_stable_key() -> None:
    # ``repr`` order puts "20" before "3", unlike numeric order, so the result
    # is stable regardless of the set's iteration order.
    assert cache_module._canonical_cache_value({3, 20}) == [20, 3]


def test_an_unrepresentable_value_falls_back_to_its_repr() -> None:
    value = object()

    assert cache_module._canonical_cache_value(value) == repr(value)


def test_settings_that_json_cannot_order_fall_back_to_repr() -> None:
    settings = {1: "first", "second": 2}

    assert cache_module._analysis_settings_fingerprint(settings) == repr(settings)


def test_settings_that_are_json_serializable_produce_json() -> None:
    settings = {"b": True, "a": 1}

    assert cache_module._analysis_settings_fingerprint(settings) == json.dumps(
        settings, sort_keys=True, default=repr, separators=(",", ":")
    )
