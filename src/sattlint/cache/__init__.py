"""Cache helpers for parsed ASTs and file manifests."""
# pyright: reportUnusedFunction=false

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import pickle
import re
import secrets
import stat
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypedDict, runtime_checkable

from .. import parser_api
from ..config.defaults import PROJECT_CACHE_CONFIG_KEYS
from ..types import JsonValue
from ..utils.casefolding import unit_key
from ..utils.decoding import as_int, as_mapping, as_object_collection, as_sequence, as_str
from ..utils.env_paths import absolute_env_dir
from .classes import AnalysisReportCache, ASTCache
from .manager import (
    CacheManager,
    build_analysis_report_cache,
    build_ast_cache,
    get_cache_manager,
)

__all__ = [
    "ANALYSIS_REPORT_CACHE_VERSION",
    "CACHE_FOUNDATION_VERSION",
    "CACHE_KEY_SCHEMA_VERSION",
    "CACHE_MODEL_VERSION",
    "CACHE_VERSION",
    "ASTCache",
    "AnalysisReportCache",
    "CacheManager",
    "CacheManifest",
    "CachePruneResult",
    "CacheableReport",
    "ManifestDocument",
    "ManifestEntry",
    "ManifestSnapshot",
    "analysis_report_cache_generation",
    "build_analysis_report_cache",
    "build_ast_cache",
    "cache_dir_location",
    "cacheable_report_payload",
    "capture_manifest_snapshot",
    "compute_analysis_report_cache_key",
    "get_cache_dir",
    "get_cache_dir_or_none",
    "get_cache_manager",
    "manifest_snapshot_still_current",
    "payloads_over_budget",
    "snapshot_manifest",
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


CACHE_VERSION = (
    21  # Bump when cached AST semantics, diagnostics detail, manifest entries, or companion record shapes change.
)
# Bumped to 9 with the blank-root fix: an entry built when an empty program_dir
# searched the process working directory must not be replayed.
# Bumped to 10 when the file snapshot moved into a signed manifest beside the
# payload: an entry without one cannot be proven current before it is unpickled.
# Bumped to 11 when the target completeness cache record gained parser diagnostic details.
ANALYSIS_REPORT_CACHE_VERSION = 11
#: A parsed project graph is tens to hundreds of megabytes and every distinct
#: directory setting and target produces its own entry, so abandoned
#: configurations would otherwise accumulate without limit. The least recently
#: used payloads are dropped once the family exceeds this budget.
CACHE_PAYLOAD_BUDGET_BYTES = 4 * 1024**3
#: Entries written more recently than this are never evicted, so a working set
#: that is being produced cannot lose its cache to a single oversized sibling.
CACHE_EVICTION_MIN_AGE_SECONDS = 7 * 24 * 60 * 60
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
#: Project graphs are larger than their source tree, and the default source
#: project budget is 512 MiB, so the entry ceiling matches it instead of
#: rejecting large but valid warm graphs. A manifest is far below the ceiling.
MAX_CACHE_ENTRY_BYTES = 512 * 1024 * 1024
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
#: How many bytes of a manifest the startup prune reads to see its header.
_MANIFEST_HEAD_BYTES = len(_MANIFEST_CACHE_MAGIC) + _SIGNATURE_HEX_LENGTH + 1
#: Windows reports a symlink or another reparse point through
#: ``st_file_attributes``, where ``lstat`` alone cannot see a junction.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

#: Module prefixes whose classes a cached project graph and report can hold.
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


@dataclass(frozen=True)
class CachePruneResult:
    ast_payload_entries: int = 0
    ast_manifest_entries: int = 0
    analysis_report_entries: int = 0

    @property
    def removed_entries(self) -> int:
        return self.ast_payload_entries + self.ast_manifest_entries + self.analysis_report_entries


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


def _manifest_has_expected_shape(path: Path) -> bool:
    """Whether *path* holds a manifest header this module could have written.

    The startup prune only needs to know that a payload is paired with
    something that is a signed manifest, not that the signature verifies. A
    manifest written for another key or recording an older snapshot is still a
    real entry, and verifying every manifest made constructing the cache read
    the whole family. The keyed read remains the only place a manifest is
    trusted.
    """
    head = _read_regular_entry(path, read_limit=_MANIFEST_HEAD_BYTES)
    if head is None:
        return False
    signature, _body = _read_signed_envelope(head, _MANIFEST_CACHE_MAGIC)
    return signature is not None


def payloads_over_budget(payloads: Sequence[Path], now: float) -> list[Path]:
    """The least recently used payloads to drop so a cache family fits its budget.

    ``payloads`` is the family's payload set. Entries written within
    :data:`CACHE_EVICTION_MIN_AGE_SECONDS` are never returned, so a working set
    being produced cannot be evicted by an unlucky total; when those alone
    exceed the budget the cache stays over it until an entry ages out.
    """
    entries: list[tuple[float, int, Path]] = []
    total = 0
    for path in payloads:
        stat_result = _safe_stat(path)
        if stat_result is None:
            continue
        entries.append((stat_result.st_mtime, stat_result.st_size, path))
        total += stat_result.st_size
    if total <= CACHE_PAYLOAD_BUDGET_BYTES:
        return []

    eviction_cutoff = now - CACHE_EVICTION_MIN_AGE_SECONDS
    over_budget: list[Path] = []
    for modified_at, size, path in sorted(entries):
        if total <= CACHE_PAYLOAD_BUDGET_BYTES:
            break
        if modified_at > eviction_cutoff:
            continue
        over_budget.append(path)
        total -= size
    return over_budget


def _source_digest(path: Path) -> str | None:
    """SHA-256 of the bytes on disk, or of a directory's entry names.

    A manifest records the ICF directory itself so a newly added file
    invalidates the entry. A directory has no bytes to hash, so its digest
    covers the sorted names it holds: adding or removing an entry changes it.
    A regular file is hashed in bounded chunks, so proving a multi-gigabyte
    companion unchanged never holds the whole file in memory.
    """
    try:
        if path.is_dir():
            return hashlib.sha256("\0".join(sorted(entry.name for entry in path.iterdir())).encode()).hexdigest()
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_HASH_CHUNK_BYTES), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _matches_source_identity(path: Path, entry: ManifestEntry) -> bool:
    """Whether *path* still holds the revision *entry* describes.

    ``(mtime_ns, size)`` is the cheap filter; a match is confirmed by hashing
    the current bytes, so an edit that keeps the size and lands inside the
    filesystem's modification granularity is still a miss.
    """
    mtime_ns, size, digest = entry
    stat_result = _safe_stat(path)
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


def capture_manifest_snapshot(files: Iterable[Path]) -> ManifestSnapshot | None:
    """Capture one manifest and its stat proof in a single pass over *files*.

    The proof lets a later save confirm the same bytes without re-hashing every
    file on a platform where the status-change instant observes writes. An empty
    file set is not a cache entry at all.
    """
    manifest: CacheManifest = {}
    stats: list[tuple[str, int, int, int]] = []
    for path in files:
        stat_result = _safe_stat(path)
        if stat_result is None:
            return None
        digest = _source_digest(path)
        if digest is None:
            return None
        path_str = str(path)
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
    wrong graph. A missing or untrusted key, a bad magic, an entry for another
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
    if not as_mapping(files) or not files:
        return False
    for path_str, raw_entry in files.items():
        entry = _manifest_entry(raw_entry)
        if entry is None or not _matches_source_identity(Path(path_str), entry):
            return False

    return True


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
        indent=2,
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


def get_cache_dir() -> Path:
    cache_dir = cache_dir_location()
    cache_dir.mkdir(parents=True, exist_ok=True)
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
    except OSError:
        return expanded


# One schema tag for every cache key. The parser version is read from the installed
# parser rather than embedded by hand, so a parser upgrade invalidates the key on its
# own; bump this tag only when the key's inputs or their encoding change.
# Version 2 adds the project's [string_capacities] table to the key.
# Version 3 adds the cached model version and the signed manifest.
# Version 4 adds generation and analyzer-version tokens so stale entries can be pruned automatically.
CACHE_KEY_SCHEMA_VERSION = 4
#: The shape of the project and AST model a cache entry holds. A pickle is decoded
#: against the classes loaded now, so an entry written by a build with a different
#: model shape must miss even when the key schema is unchanged. Bump this when a
#: cached model class gains, loses, or reorders a field. Version 2 added the
#: source span to analyzer issues, which a cached report is decoded into. Version 3
#: moved the analyzer issue record into the findings package, which changes the
#: module path a cached report pickles it under.
CACHE_MODEL_VERSION = 3
#: The resolution foundation a cached entry was resolved with: symbol tables, the
#: type graph, scope lookup, and the module-type index. A change there changes the
#: findings without changing the shape of a cached record, so it needs its own
#: version rather than a model bump. Bump this when the modules under
#: ``sattlint/resolution`` change behavior; ``tests/cache/test_resolution_cache_versions.py``
#: pins their digest and fails until this is bumped. Version 1 introduced it;
#: version 2 added the diagnostic-free probe for callers that test prefixes;
#: version 3 keeps every same-named module-type definition visible to resolution;
#: version 4 lets a compiled runtime picture expand a private dependency type;
#: version 5 lets runtime picture reconstruction opt out of source-level privacy
#: when a private type is nested inside a public one; version 8 resolves quoted
#: identifier segments through the parser's segment model; version 9 caches
#: parsed identifier reference segments per scope lookup; version 10 caches
#: scope path tuples, nearest declarations, typedef static envs, and bounds the
#: canonical-path key cache.
CACHE_FOUNDATION_VERSION = 10
# The analysis foundation (type graph + typedef/moduletype/datatype indices + symbol skeleton) is
# derived per run from the parsed ASTs and is not persisted: a restored foundation holds symbol
# objects from a different parse than the one the analyzers hold, so identity-based lookups
# silently miss. AST reuse is the supported cold-start saving.

_SINGLE_PATH_CONFIG_KEYS = frozenset({"program_dir", "ABB_lib_dir", "icf_dir"})
_PATH_LIST_CONFIG_KEYS = frozenset({"other_lib_dirs"})

#: The analyzer scope generation folded into report keys. Bump when the report
#: input view changes without changing the cached model shape.
ANALYSIS_SCOPE_VERSION = 3
_GRAPH_KEY_PREFIX = "g1"
_ANALYSIS_REPORT_KEY_PREFIX = "r1"
_KEY_TOKEN_LENGTH = 16
_CACHE_KEY_DIGEST_LENGTH = 64
_GRAPH_KEY_PATTERN = re.compile(
    rf"^{_GRAPH_KEY_PREFIX}\.([0-9a-f]{{{_KEY_TOKEN_LENGTH}}})\.([0-9a-f]{{{_CACHE_KEY_DIGEST_LENGTH}}})$"
)
_LEGACY_GRAPH_KEY_PATTERN = re.compile(rf"^[0-9a-f]{{{_CACHE_KEY_DIGEST_LENGTH}}}$")
_ANALYSIS_REPORT_KEY_PATTERN = re.compile(
    rf"^{_ANALYSIS_REPORT_KEY_PREFIX}\.([0-9a-f]{{{_KEY_TOKEN_LENGTH}}})"
    rf"\.([0-9a-f]{{{_KEY_TOKEN_LENGTH}}})\.([0-9a-f]{{{_CACHE_KEY_DIGEST_LENGTH}}})$"
)


def _key_token(value: str) -> str:
    """A short stable token used for grouping cache entries by generation."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:_KEY_TOKEN_LENGTH]


def _graph_cache_generation() -> str:
    return _key_token(
        ":".join(
            (
                str(CACHE_VERSION),
                str(CACHE_KEY_SCHEMA_VERSION),
                str(CACHE_MODEL_VERSION),
                str(CACHE_FOUNDATION_VERSION),
                parser_api.PARSER_VERSION,
            )
        )
    )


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


def _graph_cache_key_generation(key: str) -> str | None:
    match = _GRAPH_KEY_PATTERN.fullmatch(key)
    return None if match is None else match.group(1)


def _graph_cache_key_is_unreachable(key: str) -> bool:
    """Whether a graph-cache key cannot be read by this build.

    Structured keys carry the generation that wrote them; a plain 64-digit key
    is a legacy entry from before the token was added.
    """
    generation = _graph_cache_key_generation(key)
    if generation is not None:
        return generation != _graph_cache_generation()
    return _LEGACY_GRAPH_KEY_PATTERN.fullmatch(key) is not None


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
    return f"{_GRAPH_KEY_PREFIX}.{_graph_cache_generation()}.{_cache_key_digest(payload)}"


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
