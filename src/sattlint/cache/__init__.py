"""Analysis report cache and signed manifest helpers."""
# pyright: reportUnusedFunction=false

from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import os
import pickle
import re
import secrets
import stat
import threading
import uuid
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypedDict, runtime_checkable

from .. import parser_api
from ..config.defaults import PROJECT_CACHE_CONFIG_KEYS
from ..core.instrumentation import (
    PipelineStage,
    record_entry_stated,
    record_file_hashed,
    record_root_listing,
    track_stage,
)
from ..types import JsonValue
from ..utils.casefolding import unit_key
from ..utils.decoding import as_int, as_mapping, as_object_collection, as_sequence, as_str
from ..utils.env_paths import absolute_env_dir
from .classes import AnalysisReportCache
from .manager import (
    CacheManager,
    build_analysis_report_cache,
    build_unit_result_cache,
    cache_dir_is_writable,
    get_cache_manager,
)

__all__ = [
    "ANALYSIS_REPORT_CACHE_VERSION",
    "CACHE_FOUNDATION_VERSION",
    "CACHE_KEY_SCHEMA_VERSION",
    "CACHE_MODEL_VERSION",
    "AnalysisReportCache",
    "CacheManager",
    "CacheManifest",
    "CacheableReport",
    "ManifestDocument",
    "ManifestEntry",
    "ManifestSnapshot",
    "analysis_report_cache_generation",
    "build_analysis_report_cache",
    "build_unit_result_cache",
    "cache_dir_is_writable",
    "cache_dir_location",
    "cacheable_report_payload",
    "capture_manifest_snapshot",
    "compute_analysis_report_cache_key",
    "get_cache_dir",
    "get_cache_dir_or_none",
    "get_cache_manager",
    "manifest_digest",
    "manifest_snapshot_matches_sources",
    "manifest_snapshot_still_current",
    "snapshot_manifest",
]

# Re-export unit result cache names for convenience.
from .unit_results import (
    UNIT_RESULT_CACHE_VERSION,
    UNIT_RESULT_KEY_SCHEMA,
    UNIT_RESULT_MODEL_VERSION,
    CachedFinding,
    UnitResultCache,
    UnitResultRecord,
    compute_unit_result_cache_key,
    unit_result_cache_generation,
)

__all__ += [
    "UNIT_RESULT_CACHE_VERSION",
    "UNIT_RESULT_KEY_SCHEMA",
    "UNIT_RESULT_MODEL_VERSION",
    "CachedFinding",
    "UnitResultCache",
    "UnitResultRecord",
    "compute_unit_result_cache_key",
    "unit_result_cache_generation",
]

#: One manifest entry: the modification instant, the size, and the SHA-256 of the
#: exact bytes the cached payload was built from.
type ManifestEntry = tuple[int, int, str]

#: One manifest maps every tracked source path to its recorded revision.
type CacheManifest = dict[str, ManifestEntry]

#: Whether the status-change instant is usable to prove a snapshot unchanged
#: without re-hashing every file. Like the manifest verdict memo, this is true
#: only on POSIX: Windows keeps the creation instant in ``st_ctime_ns``.
_MANIFEST_SNAPSHOT_STATS_ARE_SOUND = os.name == "posix"

#: A bounded process-local digest memo is sound only where ``st_ctime_ns``
#: moves on every write and cannot be restored. Windows keeps the creation
#: instant, so it hashes every file on every check.
_SOURCE_DIGEST_MEMO_IS_SOUND = os.name == "posix"
_SOURCE_DIGEST_MEMO_LIMIT = 512
_SOURCE_DIGEST_MEMO: OrderedDict[tuple[object, ...], str] = OrderedDict()
_SOURCE_DIGEST_MEMO_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class ManifestSnapshot:
    """A file manifest paired with the cheap stats captured beside it.

    The manifest is the durable form written to disk. ``stats`` is the in-process
    proof captured by the same scan, so a save can confirm the files still match
    the bytes the expensive work read without hashing them twice. It is never
    serialized. ``ctime_ns`` is checked only where it observes a status change;
    elsewhere the save falls back to hashing the manifest again.
    """

    manifest: CacheManifest
    #: ``(path, mtime_ns, size, ctime_ns)`` for every manifest entry.
    stats: tuple[tuple[str, int, int, int], ...]


class ManifestDocument(TypedDict):
    """The signed body of a manifest file, typed once when it is read.

    The body names the cache key it belongs to, so a manifest copied onto
    another key is not trusted for that key either, and it carries the source
    snapshot the paired payload was built from.
    """

    cache_key: str
    files: Mapping[str, ManifestEntry]


@dataclass(frozen=True, slots=True)
class AnalysisReportKeyTokens:
    """The analyzer family and version tokens embedded in a report cache key."""

    family: str
    version: str


ANALYSIS_REPORT_CACHE_VERSION = 12
_PICKLE_CACHE_MAGIC = b"SATTLINT-PICKLE-V1\n"
_MANIFEST_CACHE_MAGIC = b"SATTLINT-MANIFEST-V2\n"
_SIGNATURE_HEX_LENGTH = hashlib.sha256().digest_size * 2
_PICKLE_HMAC_KEY_NAME = ".sattlint-cache-key"
#: The key lives in a directory of its own inside the SattLint cache tree, so a
#: cache clear or a directory copy cannot carry it along with the entries it
#: signs, and no payload glob matches it.
_PICKLE_HMAC_KEY_DIR_NAME = "signing"
_PICKLE_HMAC_SIZE = 32
#: A single cache entry larger than this is refused instead of read into memory.
#: A report and its manifest are both far below it.
MAX_CACHE_ENTRY_BYTES = 64 * 1024 * 1024
#: The descriptor flags every cache entry open uses. ``O_NONBLOCK`` makes the
#: open return instead of waiting, so a FIFO entry is refused by the
#: regular-file check instead of blocking the process. ``O_NOFOLLOW`` is absent
#: on Windows, where the reparse-point check refuses a link instead.
#: ``O_BINARY`` keeps the Windows C runtime from translating newlines and from
#: treating a ``0x1a`` byte inside a pickle as end of file: an entry is bytes on
#: every platform, and a text-mode read would truncate a payload and turn it
#: into a silent cache miss.
_CACHE_ENTRY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NONBLOCK", 0)
)
#: Windows reports a symlink or another reparse point through
#: ``st_file_attributes``, where ``lstat`` alone cannot see a junction.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

#: Module prefixes whose classes a cached report can hold.
#: SattLint rewrites every cacheable model, so its own package is allowed.
_ALLOWED_PICKLE_MODULE_PREFIXES = ("sattlint", "sattline_parser")
#: Read size for a manifest digest. Hashing streams the file, so a rejected or
#: oversized source is never loaded whole just to prove it is unchanged.
_HASH_CHUNK_BYTES = 1024 * 1024
#: Stdlib modules the parser and report models use in their pickle state.
#: Submodules are covered by the prefix rule below.
_ALLOWED_PICKLE_MODULES = frozenset(
    {
        "builtins",
        "collections",
        "copyreg",
        "dataclasses",
        "datetime",
        "decimal",
        "enum",
        "ntpath",
        "pathlib",
        "posixpath",
        "re",
        "uuid",
    }
)
#: Explicitly allowed names for modules that also expose code-building globals.
#: A prefix rule over these modules would admit ``types.CodeType`` and the
#: ``functools`` helpers that can wrap an arbitrary callable.
_ALLOWED_PICKLE_MODULE_NAMES: dict[str, frozenset[str]] = {
    "functools": frozenset({"partial"}),
    "types": frozenset({"MappingProxyType"}),
}
#: Builtins a legitimate payload needs. ``find_class`` hands the pickler a
#: callable, so the set is explicit rather than every builtin.
_ALLOWED_PICKLE_BUILTINS = frozenset(
    {
        "bool",
        "bytearray",
        "bytes",
        "classmethod",
        "complex",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "object",
        "property",
        "range",
        "set",
        "slice",
        "staticmethod",
        "str",
        "tuple",
    }
)


def _as_mapping(value: object) -> Mapping[str, object] | None:
    """A decoded payload mapping, or ``None`` when the value is not one."""
    return value if as_mapping(value) else None


@runtime_checkable
class CacheableReport(Protocol):
    """A report that can hand the report cache a smaller durable projection."""

    def cache_payload(self) -> object: ...


def cacheable_report_payload(report: object) -> object:
    """The form of ``report`` the report cache persists.

    A report may carry run-scoped evidence that is far larger than its findings and
    is regenerated by whichever analyzer needs it. Such a report offers
    :meth:`CacheableReport.cache_payload`; only that projection is written, so a
    cache hit restores the findings without paying for evidence no reader asks for.
    """
    if isinstance(report, CacheableReport):
        return report.cache_payload()
    return report


def _safe_stat(path: Path) -> os.stat_result | None:
    record_entry_stated()
    try:
        return path.stat()
    except OSError:
        return None


def _read_regular_entry(path: Path, *, read_limit: int, size_limit: int = MAX_CACHE_ENTRY_BYTES) -> bytes | None:
    """Read a bounded prefix of a regular, unlinked cache entry.

    A cache entry is untrusted storage. A symlink can point at another user's
    file, a FIFO has no bytes but blocks every reader forever, and an oversized
    file would be allocated whole before any header could refuse it. ``lstat``
    refuses a link or a non-regular entry, the open uses ``O_NOFOLLOW`` and
    ``O_NONBLOCK`` so a swapped link or a FIFO is refused without waiting, and
    ``fstat`` re-checks the descriptor that was actually opened. Every failure
    is a cache miss, never an error.

    ``read_limit`` bounds how much is returned and ``size_limit`` how large the
    entry may be at all, so a caller that only needs a header still refuses an
    entry that is too large to ever be read.
    """
    try:
        link_info = path.lstat()
    except OSError:
        return None
    if _is_symlink_or_reparse_point(link_info) or not stat.S_ISREG(link_info.st_mode):
        return None
    if link_info.st_size > size_limit:
        return None
    try:
        fd = os.open(path, _CACHE_ENTRY_FLAGS)
    except OSError:
        return None
    chunks: list[bytes] = []
    try:
        info = os.fstat(fd)
        if _is_symlink_or_reparse_point(info) or not stat.S_ISREG(info.st_mode) or info.st_size > size_limit:
            return None
        remaining = read_limit
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        # A whole-entry read must have read the whole entry: a shorter result
        # means the file was truncated or replaced mid-read.
        if read_limit >= size_limit and os.fstat(fd).st_size != len(data):
            return None
    except OSError:
        return None
    finally:
        os.close(fd)
    return data


def _regular_cache_entry_is_available(path: Path, *, size_limit: int = MAX_CACHE_ENTRY_BYTES) -> bool:
    """Whether *path* is a regular, non-link cache file within the read ceiling.

    This is a cheap preflight check only. The keyed reader still opens and
    verifies the bytes it uses; checking availability lets a batch caller refuse
    a missing entry before paying any unpickle cost for its siblings.
    """
    try:
        info = path.lstat()
    except OSError:
        return False
    if _is_symlink_or_reparse_point(info) or not stat.S_ISREG(info.st_mode):
        return False
    return 0 < info.st_size <= size_limit


def _source_digest(path: Path) -> str | None:
    """SHA-256 of the bytes on disk, or of a directory's entry names.

    A manifest records the ICF directory itself so a newly added file
    invalidates the entry. A directory has no bytes to hash, so its digest
    covers the sorted names it holds: adding or removing an entry changes it.
    A regular file is hashed in bounded chunks, so proving a multi-gigabyte
    companion unchanged never holds the whole file in memory. On POSIX a
    bounded process-local memo keeps a digest while the recorded status-change
    instant and file identity still match; Windows hashes on every call.
    """
    try:
        info = path.stat()
    except OSError:
        return None
    memo_key: tuple[object, ...] | None = None
    if _SOURCE_DIGEST_MEMO_IS_SOUND:
        memo_key = (
            str(path),
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        with _SOURCE_DIGEST_MEMO_LOCK:
            cached = _SOURCE_DIGEST_MEMO.get(memo_key)
            if cached is not None:
                _SOURCE_DIGEST_MEMO.move_to_end(memo_key)
                return cached
    if stat.S_ISDIR(info.st_mode):
        try:
            record_root_listing()
            digest = hashlib.sha256("\0".join(sorted(entry.name for entry in path.iterdir())).encode()).hexdigest()
        except OSError:
            return None
    else:
        try:
            digest_obj = hashlib.sha256()
            byte_count = 0
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
                    digest_obj.update(chunk)
                    byte_count += len(chunk)
        except OSError:
            return None
        record_file_hashed(byte_count)
        digest = digest_obj.hexdigest()
    if memo_key is not None:
        with _SOURCE_DIGEST_MEMO_LOCK:
            _SOURCE_DIGEST_MEMO[memo_key] = digest
            _SOURCE_DIGEST_MEMO.move_to_end(memo_key)
            while len(_SOURCE_DIGEST_MEMO) > _SOURCE_DIGEST_MEMO_LIMIT:
                _SOURCE_DIGEST_MEMO.popitem(last=False)
    return digest


def _matches_source_identity(path: Path, entry: ManifestEntry, *, status: os.stat_result | None = None) -> bool:
    """Whether *path* still holds the revision *entry* describes.

    ``(mtime_ns, size)`` is the cheap filter; a match is confirmed by hashing
    the current bytes, so an edit that keeps the size and lands inside the
    filesystem's modification granularity is still a miss.
    """
    mtime_ns, size, digest = entry
    stat_result = _safe_stat(path) if status is None else status
    if stat_result is None or stat_result.st_mtime_ns != mtime_ns or stat_result.st_size != size:
        return False
    current_digest = _source_digest(path)
    return current_digest is not None and hmac.compare_digest(current_digest, digest)


def _manifest_entry(value: object) -> ManifestEntry | None:
    """One recorded revision, or ``None`` when the value is not one."""
    if not as_sequence(value) or len(value) != 3:
        return None
    mtime_ns, size, digest = value
    if not as_int(mtime_ns) or not as_int(size) or not as_str(digest):
        return None
    return (mtime_ns, size, digest)


def _manifest_document(loaded: object) -> ManifestDocument | None:
    """The signed body as a typed document, or ``None`` when a field is not one.

    A body that omits the cache key or the snapshot, or that records a revision
    which is not three values, is not a document this reader trusts.
    """
    if not as_mapping(loaded):
        return None
    cache_key = loaded.get("cache_key")
    raw_files = loaded.get("files")
    if not as_str(cache_key) or not as_mapping(raw_files):
        return None
    files: dict[str, ManifestEntry] = {}
    for path_str, raw_entry in raw_files.items():
        entry = _manifest_entry(raw_entry)
        if entry is None:
            return None
        files[path_str] = entry
    return ManifestDocument(cache_key=cache_key, files=files)


def manifest_digest(manifest: CacheManifest) -> str:
    """The compact stable digest of one manifest's paths and revisions."""
    canonical = [[path, [mtime_ns, size, digest]] for path, (mtime_ns, size, digest) in sorted(manifest.items())]
    encoded = json.dumps(canonical, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def capture_manifest_snapshot(
    files: Iterable[Path],
    *,
    source_proofs: Mapping[Path, parser_api.SourceSnapshot] | None = None,
) -> ManifestSnapshot | None:
    """Capture one manifest and its stat proof in a single pass over *files*.

    ``source_proofs`` supplies the exact SHA-256 and metadata a parser load
    already read for source artifacts, so those files are not opened and
    hashed again. Remaining inputs are statted and hashed now. The proof lets a
    later save confirm the same bytes without re-hashing every file on a
    platform where the status-change instant observes writes. An empty file
    set is not a cache entry at all.
    """
    proofs: Mapping[Path, parser_api.SourceSnapshot] = {} if source_proofs is None else source_proofs
    with track_stage(PipelineStage.CACHE_MANIFEST):
        manifest: CacheManifest = {}
        stats: list[tuple[str, int, int, int]] = []
        for path in files:
            path_str = str(path)
            proof = proofs.get(path)
            if proof is not None:
                manifest[path_str] = (proof.mtime_ns, proof.size, proof.sha256)
                stats.append((path_str, proof.mtime_ns, proof.size, proof.ctime_ns))
                continue
            stat_result = _safe_stat(path)
            if stat_result is None:
                return None
            digest = _source_digest(path)
            if digest is None:
                return None
            manifest[path_str] = (stat_result.st_mtime_ns, stat_result.st_size, digest)
            stats.append((path_str, stat_result.st_mtime_ns, stat_result.st_size, stat_result.st_ctime_ns))
        if not manifest:
            return None
        return ManifestSnapshot(manifest=manifest, stats=tuple(stats))


def manifest_snapshot_still_current(snapshot: ManifestSnapshot) -> bool:
    """Whether *snapshot* still describes the files on disk.

    The recorded modification instant and size must match every entry, and on a
    platform with an observable status-change instant the status-change instant
    must match too so a same-size edit with a restored modification instant is
    still noticed.
    """
    if len(snapshot.stats) != len(snapshot.manifest):
        return False
    for path_str, mtime_ns, size, ctime_ns in snapshot.stats:
        info = _safe_stat(Path(path_str))
        if info is None or info.st_mtime_ns != mtime_ns or info.st_size != size:
            return False
        if _MANIFEST_SNAPSHOT_STATS_ARE_SOUND and info.st_ctime_ns != ctime_ns:
            return False
    return True


def manifest_snapshot_matches_sources(snapshot: ManifestSnapshot) -> bool:
    """Whether *snapshot* still matches the files, including digest proof.

    Stat validation is sufficient only where the recorded status-change instant
    observes every write. On platforms without that proof, such as Windows
    where ``st_ctime_ns`` is the creation instant, the recorded source digests
    are verified so a same-size edit with a restored modification time cannot
    reuse an old result.
    """
    if not manifest_snapshot_still_current(snapshot):
        return False
    if not _MANIFEST_SNAPSHOT_STATS_ARE_SOUND:
        return _validate_manifest(snapshot.manifest)
    return True


def _snapshot_manifest(files: Iterable[Path]) -> CacheManifest | None:
    snapshot = capture_manifest_snapshot(files)
    return None if snapshot is None else snapshot.manifest


def snapshot_manifest(files: Iterable[Path]) -> CacheManifest | None:
    """The manifest *files* describe right now, or ``None`` when one is unreadable.

    A caller that is about to do expensive work captures this first and hands it
    to the cache's ``save``, so a file that changes in between cannot be paired
    with a result built from the older bytes.
    """
    return _snapshot_manifest(files)


def _load_manifest_payload(path: Path, *, cache_key: str) -> CacheManifest | None:
    """Read a manifest signed for ``cache_key``, or ``None`` when it is untrusted.

    The payload and the manifest are both signed, and both carry the cache key
    they belong to: otherwise a writer who can reach the cache directory could
    copy one target's entry onto another key and have the next run accept the
    wrong report. A missing or untrusted key, a bad magic, an entry for another
    key, a wrong signature length, and a signature mismatch are all a cache
    miss, never an error.
    """
    raw_bytes = _read_regular_entry(path, read_limit=MAX_CACHE_ENTRY_BYTES)
    if raw_bytes is None:
        return None

    signature, body = _read_signed_envelope(raw_bytes, _MANIFEST_CACHE_MAGIC)
    if signature is None:
        return None

    key = _read_pickle_hmac_key(_pickle_hmac_key_path())
    if key is None:
        return None

    expected_signature = hmac.new(key, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None

    try:
        loaded = json.loads(body)
    except ValueError:
        return None

    document = _manifest_document(loaded)
    if document is None or document["cache_key"] != cache_key:
        return None
    return dict(document["files"])


def _validate_manifest(files: object) -> bool:
    """Whether every recorded revision still matches the files on disk.

    The stat pass checks every path and its cheap metadata first, so one moved
    file skips hashing every unrelated file. The hash pass then confirms the
    recorded digests through the bounded POSIX digest memo or full hashing.
    """
    with track_stage(PipelineStage.CACHE_MANIFEST):
        if not as_mapping(files) or not files:
            return False
        checked: list[tuple[Path, ManifestEntry, os.stat_result]] = []
        for path_str, raw_entry in files.items():
            entry = _manifest_entry(raw_entry)
            if entry is None:
                return False
            path = Path(path_str)
            status = _safe_stat(path)
            mtime_ns, size, _digest = entry
            if status is None or status.st_mtime_ns != mtime_ns or status.st_size != size:
                return False
            checked.append((path, entry, status))
        return all(_matches_source_identity(path, entry, status=status) for path, entry, status in checked)


def _pickle_global_is_allowed(module: str, name: str) -> bool:
    """Whether a cached payload may reference ``module.name``."""
    if module == "builtins":
        return name in _ALLOWED_PICKLE_BUILTINS
    allowed_names = _ALLOWED_PICKLE_MODULE_NAMES.get(module)
    if allowed_names is not None:
        return name in allowed_names
    if any(module == prefix or module.startswith(f"{prefix}.") for prefix in _ALLOWED_PICKLE_MODULE_PREFIXES):
        return True
    return any(module == allowed or module.startswith(f"{allowed}.") for allowed in _ALLOWED_PICKLE_MODULES)


class _RestrictedUnpickler(pickle.Unpickler):
    """An unpickler that resolves only the globals a cache payload uses.

    A pickle is executable code, and the signature only proves the file came
    from whoever holds the key. Restricting ``find_class`` keeps a crafted
    payload from reaching an arbitrary callable such as a process launch, even
    if it carries a valid signature. A disallowed global raises
    :class:`pickle.UnpicklingError`, which the caller treats as a cache miss.
    """

    def find_class(self, module: str, name: str) -> object:
        if not _pickle_global_is_allowed(module, name):
            raise pickle.UnpicklingError(f"cache payload references a disallowed global: {module}.{name}")
        return super().find_class(module, name)


def _load_pickle_payload(path: Path) -> object | None:
    payload_bytes = _read_regular_entry(path, read_limit=MAX_CACHE_ENTRY_BYTES)
    if payload_bytes is None:
        return None

    signature, pickled_payload = _read_signed_pickle_envelope(payload_bytes)
    if signature is None:
        return None

    # Reading never creates the key: a payload whose key is absent cannot be
    # verified, so the entry is a miss rather than a reason to write state.
    key = _read_pickle_hmac_key(_pickle_hmac_key_path())
    if key is None:
        return None

    expected_signature = hmac.new(key, pickled_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None

    try:
        return _RestrictedUnpickler(io.BytesIO(pickled_payload)).load()
    except (pickle.UnpicklingError, TypeError, AttributeError, EOFError, ImportError, ValueError):
        return None


def _current_user_token() -> str:
    """A path component that separates one account's key from another's.

    The cache directory is normally per user, but a shared ``XDG_CACHE_HOME``
    (a shared home, a CI account, a container mount) puts several writers in one
    tree. The platform user id names the writer where the platform reports one.
    """
    getuid = getattr(os, "getuid", None)
    if getuid is None:  # pragma: no cover - Windows has no user ids
        return "default"
    return f"uid-{getuid()}"


def _pickle_hmac_key_path() -> Path:
    """The key file, kept inside the SattLint cache directory for this user.

    The key used to sit one level above the cache root, which on a shared home
    or CI account is a directory several users and jobs write to: an untrusted
    key there was removed and replaced, so one writer silently invalidated
    every other writer's entries. Keeping it in a per-user directory inside the
    SattLint cache tree makes it survive a cache clear and keeps two accounts
    from reaching one key.
    """
    return cache_dir_location() / _PICKLE_HMAC_KEY_DIR_NAME / _current_user_token() / _PICKLE_HMAC_KEY_NAME


def _load_or_create_pickle_hmac_key() -> bytes | None:
    key_path = _pickle_hmac_key_path()
    existing_key = _read_pickle_hmac_key(key_path)
    if existing_key is not None:
        return existing_key
    # An entry that exists but cannot be trusted is left where it is. Another
    # writer may own it, and removing it would invalidate the entries that
    # writer signed; caching is refused instead, so no payload is ever signed
    # by a key this run did not create.
    if _directory_entry_exists(key_path):
        return None

    try:
        key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        key_path.parent.chmod(0o700)
    except OSError:
        return None
    key = secrets.token_bytes(_PICKLE_HMAC_SIZE)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(key_path, flags, 0o600)
    except FileExistsError:
        return _read_pickle_hmac_key(key_path)
    except OSError:
        return None

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        _remove_file(key_path)
        return None

    return key


def _directory_entry_exists(path: Path) -> bool:
    """Whether *path* names a directory entry, without following a link."""
    try:
        path.lstat()
    except OSError:
        return False
    return True


def _is_symlink_or_reparse_point(info: os.stat_result) -> bool:
    """Whether a directory entry redirects to another path.

    ``lstat`` reports a POSIX symlink through the mode. On Windows a junction
    or other reparse point is reported through ``st_file_attributes`` instead.
    """
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _key_file_is_trusted(info: os.stat_result) -> bool:
    """Whether *info* describes a key file only this user can have written.

    POSIX ownership and permission bits are enforced where the platform
    reports them: the key must be regular, the expected size, owned by the
    current user, and inaccessible to group and other. Windows reports neither
    a useful ``st_uid`` nor a POSIX owner mode, so only the checks that exist
    there apply: a regular file that is not a reparse point.
    """
    if not stat.S_ISREG(info.st_mode) or _is_symlink_or_reparse_point(info):
        return False
    if info.st_size != _PICKLE_HMAC_SIZE:
        return False
    current_uid = getattr(os, "getuid", None)
    if current_uid is None:
        return True
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        return False
    return getattr(info, "st_uid", -1) == current_uid()


def _read_pickle_hmac_key(path: Path) -> bytes | None:
    """Read the signing key, or ``None`` when the file cannot be trusted.

    The key decides what the cache trusts, so its location is checked before
    its bytes: a symlink, a foreign owner, or a group or world readable mode
    lets another user supply a payload and a matching signature. ``lstat``
    rejects a link up front, the descriptor is opened with ``O_NOFOLLOW`` and
    ``O_NONBLOCK`` (so a planted FIFO is refused instead of waited on), and the
    opened descriptor is rechecked with ``fstat``, so a link swapped in between
    the two calls is still refused.
    """
    try:
        link_info = path.lstat()
    except OSError:
        return None
    if _is_symlink_or_reparse_point(link_info):
        return None

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not _key_file_is_trusted(os.fstat(fd)):
            return None
        key = os.read(fd, _PICKLE_HMAC_SIZE + 1)
    except OSError:
        return None
    finally:
        os.close(fd)

    if len(key) != _PICKLE_HMAC_SIZE:
        return None
    return key


def _read_signed_envelope(payload_bytes: bytes, magic: bytes) -> tuple[str | None, bytes]:
    """Split one signed envelope into its hex signature and body.

    A body that does not start with *magic*, a missing separator, or a
    signature of the wrong length is not an envelope this module wrote.
    """
    if not payload_bytes.startswith(magic):
        return None, b""

    remainder = payload_bytes[len(magic) :]
    signature, separator, body = remainder.partition(b"\n")
    if separator != b"\n" or len(signature) != _SIGNATURE_HEX_LENGTH:
        return None, b""

    try:
        return signature.decode("ascii"), body
    except UnicodeDecodeError:
        return None, b""


def _read_signed_pickle_envelope(payload_bytes: bytes) -> tuple[str | None, bytes]:
    return _read_signed_envelope(payload_bytes, _PICKLE_CACHE_MAGIC)


def _save_pickle_payload(path: Path, payload: object) -> None:
    key = _load_or_create_pickle_hmac_key()
    if key is None:
        raise OSError(f"Could not create the cache signing key for {path}")

    pickled_payload = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
    envelope_bytes = len(_PICKLE_CACHE_MAGIC) + _SIGNATURE_HEX_LENGTH + 1
    if envelope_bytes + len(pickled_payload) > MAX_CACHE_ENTRY_BYTES:
        # An entry above the read ceiling could never be loaded, so writing it
        # would only cost time and disk space.
        raise OSError(f"cache entry for {path} exceeds the {MAX_CACHE_ENTRY_BYTES}-byte read ceiling")
    signature = hmac.new(key, pickled_payload, hashlib.sha256).hexdigest().encode("ascii")
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")

    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(_PICKLE_CACHE_MAGIC)
            handle.write(signature)
            handle.write(b"\n")
            handle.write(pickled_payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError:
        _remove_file(temp_path)
        raise


def _remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _save_manifest_payload(path: Path, manifest: CacheManifest, *, cache_key: str) -> None:
    """Write a manifest atomically, owner-only, signed for ``cache_key``.

    The payload is signed; an unsigned manifest beside it is the weak link,
    because a writer who can replace the manifest can pair a signed old payload
    with a fresh-looking file snapshot. The signature covers the JSON body, and
    the body names the cache key it belongs to, so a manifest copied onto
    another key is not trusted for that key either.
    """
    key = _load_or_create_pickle_hmac_key()
    if key is None:
        raise OSError(f"Could not create the cache signing key for {path}")

    body = json.dumps(
        {"cache_key": cache_key, "files": manifest},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    signature = hmac.new(key, body, hashlib.sha256).hexdigest().encode("ascii")
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(_MANIFEST_CACHE_MAGIC)
            handle.write(signature)
            handle.write(b"\n")
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError:
        _remove_file(temp_path)
        raise


def cache_dir_location() -> Path:
    """The cache directory path without creating it."""
    if os.name == "nt":
        base = absolute_env_dir("APPDATA") or Path.home() / "AppData" / "Roaming"
        return base / "sattlint" / "cache"
    base = absolute_env_dir("XDG_CACHE_HOME") or Path.home() / ".cache"
    return base / "sattlint"


def _create_missing_directories(directory: Path) -> None:
    """Create *directory* and missing ancestors with owner-only mode.

    The parser's AST cache refuses any ancestor another user can write, and a
    plain ``mkdir(parents=True)`` creates intermediate directories with the
    process umask (commonly group-writable under ``umask 0002``), which makes
    the parser disable its cache on the first run. Creating only missing levels
    with ``0700`` keeps a fresh cache private without changing directories the
    user already owns.
    """
    missing: list[Path] = []
    current = directory
    while True:
        try:
            current.lstat()
            break
        except FileNotFoundError:
            missing.append(current)
            parent = current.parent
            if parent == current:
                break
            current = parent
        except OSError:
            break
    for item in reversed(missing):
        with contextlib.suppress(FileExistsError):
            item.mkdir(mode=0o700)


def get_cache_dir() -> Path:
    cache_dir = cache_dir_location()
    _create_missing_directories(cache_dir)
    cache_dir.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix":
        cache_dir.chmod(0o700)
    return cache_dir


def get_cache_dir_or_none() -> Path | None:
    """The cache directory, or ``None`` when it cannot be created.

    Every caller that persists something degrades to running without a cache
    instead of aborting the invocation, so the unusable-directory path has one
    spelling and one place to test.
    """
    try:
        return get_cache_dir()
    except OSError:
        return None


def _normalize_cache_dir(cache_dir: Path) -> Path:
    expanded = cache_dir.expanduser()
    try:
        return expanded.resolve()
    except (OSError, RuntimeError):
        return expanded


# One schema tag for every cache key. The parser version is read from the installed
# parser rather than embedded by hand, so a parser upgrade invalidates the key on its
# own; bump this tag only when the key's inputs or their encoding change.
# Version 2 adds the project's [string_capacities] table to the key.
# Version 3 adds the cached model version and the signed manifest.
# Version 4 adds analyzer-family and version tokens so stale entries can be pruned automatically.
CACHE_KEY_SCHEMA_VERSION = 4
#: The shape of the project and AST model a cache entry holds. A pickle is decoded
#: against the classes loaded now, so an entry written by a build with a different
#: model shape must miss even when the key schema is unchanged. Bump this when a
#: cached model class gains, loses, or reorders a field. Version 2 added the
#: source span to analyzer issues, which a cached report is decoded into. Version 3
#: moved the analyzer issue record into the findings package, which changes the
#: module path a cached report pickles it under.
CACHE_MODEL_VERSION = 3
#: The resolution foundation a cached entry was resolved with: the analyzer
#: semantic adapter, scope lookup, record expansion, and module-type selection.
#: A change there changes the findings without changing the shape of a cached
#: record, so it needs its own version rather than a model bump. Bump this when
#: the modules under ``sattlint/resolution`` change behavior;
#: ``tests/cache/test_resolution_cache_versions.py`` pins their digest and fails
#: until this is bumped. Version 9 adopted the parser semantic APIs;
#: version 10 bounded the canonical-path key cache; version 11 caches the
#: folded segment key on each canonical path; version 12 reuses the loaded
#: parser project index from the resolution adapter; version 13 resolves module
#: types through the shared parser target view without building a scope graph;
#: version 14 removes the legacy scope fallbacks and requires parser-backed
#: contexts throughout; version 15 replaces the graph-mirrored program
#: registries with the attached parser project and accepted program view;
#: version 16 resolves targets directly from the accepted parser project view
#: and removes unreachable adapter paths; version 19 caches resolved field path
#: text across analyzer scope contexts.
CACHE_FOUNDATION_VERSION = 19
# The variable-analysis foundation is derived per run from the parsed project and is
# not persisted: restored state holds objects from a different parse or analysis run,
# so identity-based lookups would silently miss.

_SINGLE_PATH_CONFIG_KEYS = frozenset({"program_dir", "ABB_lib_dir", "icf_dir"})
_PATH_LIST_CONFIG_KEYS = frozenset({"other_lib_dirs"})

#: The analyzer scope generation folded into report keys. Bump when the report
#: input view changes without changing the cached model shape.
ANALYSIS_SCOPE_VERSION = 3
_ANALYSIS_REPORT_KEY_PREFIX = "r1"
_KEY_TOKEN_LENGTH = 16
_CACHE_KEY_DIGEST_LENGTH = 64
_ANALYSIS_REPORT_KEY_PATTERN = re.compile(
    rf"^{_ANALYSIS_REPORT_KEY_PREFIX}\.([0-9a-f]{{{_KEY_TOKEN_LENGTH}}})"
    rf"\.([0-9a-f]{{{_KEY_TOKEN_LENGTH}}})\.([0-9a-f]{{{_CACHE_KEY_DIGEST_LENGTH}}})$"
)


def _key_token(value: str) -> str:
    """A short stable token used for grouping cache entries by generation."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:_KEY_TOKEN_LENGTH]


def analysis_report_cache_generation() -> str:
    """The directory name for the active analysis-report generation."""
    return (
        f"v{ANALYSIS_REPORT_CACHE_VERSION}"
        f"-s{CACHE_KEY_SCHEMA_VERSION}"
        f"-m{CACHE_MODEL_VERSION}"
        f"-f{CACHE_FOUNDATION_VERSION}"
        f"-a{ANALYSIS_SCOPE_VERSION}"
        f"-p{parser_api.PARSER_VERSION}"
    )


def _analysis_report_cache_key_tokens(key: str) -> AnalysisReportKeyTokens | None:
    """The analyzer-family and version tokens of a structured report key."""
    match = _ANALYSIS_REPORT_KEY_PATTERN.fullmatch(key)
    return None if match is None else AnalysisReportKeyTokens(match.group(1), match.group(2))


def _analysis_report_family_tokens(analyzer_key: str, analyzer_version: str | None) -> AnalysisReportKeyTokens:
    """The family and version tokens a report key carries for one analyzer."""
    return AnalysisReportKeyTokens(_key_token(analyzer_key), _key_token(analyzer_version or ""))


def _canonical_cache_path(raw_value: object) -> str:
    """A path as the cache sees it: expanded, trimmed, and whatever the user meant."""
    text = str(raw_value).strip()
    if not text:
        return ""
    try:
        return str(Path(text).expanduser())
    except (OSError, RuntimeError):
        return text


def _canonical_cache_path_list(raw_value: object) -> list[str]:
    """Path list with duplicates dropped, keeping the first position.

    Order stays significant because the parser searches earlier roots first; a
    repeated root is the only ordering the parser itself folds away.
    """
    if not as_sequence(raw_value):
        return [_canonical_cache_path(raw_value)]
    paths: list[str] = []
    seen: set[str] = set()
    for raw_path in raw_value:
        path = _canonical_cache_path(raw_path)
        if not path or path in seen:
            continue
        seen.add(path)
        paths.append(path)
    return paths


def _canonical_cache_value(raw_value: object) -> JsonValue:
    """A JSON-encodable value with a stable encoding for types ``repr`` orders badly."""
    if raw_value is None or isinstance(raw_value, bool | int | float | str):
        return raw_value
    if isinstance(raw_value, Path):
        return str(raw_value)
    if as_mapping(raw_value):
        return {str(key): _canonical_cache_value(value) for key, value in raw_value.items()}
    if as_object_collection(raw_value):
        converted = [_canonical_cache_value(item) for item in raw_value]
        return sorted(converted, key=repr) if isinstance(raw_value, set | frozenset) else converted
    # Config has only string-keyed mappings, but a non-string key must keep repr so the key does not drift.
    return repr(raw_value)


def _cache_key_digest(payload: object) -> str:
    """Hash a key payload: JSON with sorted object keys and no incidental spacing."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=repr)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_cache_key(cfg: Mapping[str, object], *, analysis_target: str | None = None) -> str:
    """
    Fast cache key based only on configuration.
    File changes are handled by manifest validation.
    """
    payload: dict[str, object] = {
        "schema": CACHE_KEY_SCHEMA_VERSION,
        "model": CACHE_MODEL_VERSION,
        "foundation": CACHE_FOUNDATION_VERSION,
        "parser": parser_api.PARSER_VERSION,
        # A target is a parser-owned name, so differently spelled requests for
        # one unit must produce one entry; the parser decides which spellings
        # are the same name.
        "target": unit_key(str(analysis_target).strip()) if analysis_target is not None else None,
    }
    for key in PROJECT_CACHE_CONFIG_KEYS:
        raw_value = cfg.get(key)
        if key in _SINGLE_PATH_CONFIG_KEYS:
            payload[key] = _canonical_cache_path(raw_value)
        elif key in _PATH_LIST_CONFIG_KEYS:
            payload[key] = _canonical_cache_path_list(raw_value)
        elif key == "mode":
            # The loader accepts the mode case-insensitively, so the key must too.
            payload[key] = str(raw_value or "").strip().casefold()
        else:
            payload[key] = _canonical_cache_value(raw_value)
    payload["root_state"] = _root_state_fingerprint(cfg)
    return _cache_key_digest(payload)


def _root_state_fingerprint(cfg: Mapping[str, object]) -> list[list[JsonValue]]:
    """Whether each configured root exists, so a missing root can be cached."""
    entries: list[list[JsonValue]] = []
    raw_dirs: list[object] = [cfg.get("program_dir"), cfg.get("ABB_lib_dir"), cfg.get("icf_dir")]
    other_dirs = cfg.get("other_lib_dirs")
    if as_object_collection(other_dirs):
        raw_dirs.extend(other_dirs)
    seen: set[str] = set()
    for raw_dir in raw_dirs:
        text = _canonical_cache_path(raw_dir)
        if not text or text in seen:
            continue
        seen.add(text)
        entry: list[JsonValue] = [text, Path(text).expanduser().is_dir()]
        entries.append(entry)
    return entries


def compute_analysis_report_cache_key(
    project_cache_key: str,
    analyzer_key: str,
    *,
    analyzer_version: str | None = None,
    analysis_settings: object = None,
) -> str:
    """Derive the per-analyzer report cache key.

    ``analyzer_version`` is the spec's declared report cache marker. An entry
    for a pseudo-key that names no analyzer passes ``None``. Analyzer knobs
    under ``analysis`` change findings without changing the parsed project, so
    they are part of the key. The settings are serialized in a stable form;
    non-JSON values fall back to ``repr`` so an unrepresentable value still
    invalidates the cache instead of silently sharing an entry.
    """
    payload: dict[str, object] = {
        "schema": CACHE_KEY_SCHEMA_VERSION,
        "model": CACHE_MODEL_VERSION,
        "foundation": CACHE_FOUNDATION_VERSION,
        "parser": parser_api.PARSER_VERSION,
        "project": project_cache_key,
        "analyzer": analyzer_key,
        "analyzer_version": analyzer_version,
        # The analyzer input is now the invoked-type scope, not the full
        # dependency namespace; reports cached under the old view must not be
        # reused. Generation 3 also covers the presented-cache switch to the
        # scoped picture, so an entry written against the full project view is
        # never replayed.
        "analysis_scope": ANALYSIS_SCOPE_VERSION,
        "settings": _analysis_settings_fingerprint(analysis_settings),
    }
    tokens = _analysis_report_family_tokens(analyzer_key, analyzer_version)
    return f"{_ANALYSIS_REPORT_KEY_PREFIX}.{tokens.family}.{tokens.version}.{_cache_key_digest(payload)}"


def _analysis_settings_fingerprint(analysis_settings: object) -> str:
    if analysis_settings is None:
        return ""
    try:
        return json.dumps(analysis_settings, sort_keys=True, default=repr, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(analysis_settings)
