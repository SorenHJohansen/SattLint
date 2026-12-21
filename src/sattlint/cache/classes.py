# pyright: reportPrivateUsage=false
"""Analysis report cache implementation for sattlint.cache."""

from __future__ import annotations

import os
import pickle
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .. import cache as cache_module
from ..parser_api import PARSER_VERSION

#: How many manifest verdicts one cache instance remembers. A run has one
#: manifest per project target, so a small bound covers it while a long-lived
#: UI process cannot grow the memo with every configuration it has seen.
_MANIFEST_VERDICT_LIMIT = 64

#: Whether a manifest verdict may be reused while its recorded stats still
#: match. That is only sound where ``st_ctime_ns`` is the status-change instant
#: (POSIX): a write moves it and ``utime`` cannot put it back, so a same-size
#: edit with a restored modification instant is still noticed. Windows keeps
#: the creation instant there, so nothing a write does is visible in the stats
#: and every read must hash the files again.
_MANIFEST_VERDICT_MEMO_IS_SOUND = os.name == "posix"

#: How long a report generation directory from another install is left alone.
#: A second process can be writing its own generation (an older build running
#: beside this one) and removing its entries would unlink a payload it is about
#: to read or replace. The directory is only pruned once nothing has written to
#: it for this long, which covers a run that started before this process.
_FOREIGN_GENERATION_GRACE_SECONDS = 60 * 60

type ManifestIdentity = tuple[tuple[str, int, int, str], ...]


@dataclass(frozen=True, slots=True)
class _ManifestVerdict:
    """A proven manifest verdict and the file stats it was proven against."""

    stats: tuple[tuple[str, int, int, int], ...]
    valid: bool


def _manifest_identity(files: object) -> ManifestIdentity | None:
    """A stable identity for a manifest, or ``None`` when it is not one.

    Two entries saved at the same instant over the same bytes describe the same
    manifest, so the identity covers the paths and their recorded revisions.
    """
    if not cache_module.as_mapping(files) or not files:
        return None
    entries: list[tuple[str, int, int, str]] = []
    for path_str, raw_entry in files.items():
        entry = cache_module._manifest_entry(raw_entry)
        if entry is None:
            return None
        mtime_ns, size, digest = entry
        entries.append((path_str, mtime_ns, size, digest))
    entries.sort()
    return tuple(entries)


def _manifest_stats(identity: ManifestIdentity) -> tuple[tuple[str, int, int, int], ...] | None:
    """The cheap stat snapshot a verdict is bound to, or ``None`` when it moved.

    ``st_ctime_ns`` is part of it because on POSIX it changes on every write and
    cannot be restored with ``utime``, so an edit that keeps the size and puts
    the modification instant back is still noticed without hashing the file
    again. Callers only use this snapshot where that holds; see
    :data:`_MANIFEST_VERDICT_MEMO_IS_SOUND`.
    """
    stats: list[tuple[str, int, int, int]] = []
    for path_str, mtime_ns, size, _digest in identity:
        info = cache_module._safe_stat(Path(path_str))
        if info is None or info.st_mtime_ns != mtime_ns or info.st_size != size:
            return None
        stats.append((path_str, mtime_ns, size, info.st_ctime_ns))
    return tuple(stats)


def _newest_generation_write(path: Path) -> float | None:
    """The newest write instant in a generation directory, or ``None`` if unreadable."""
    try:
        newest = path.stat().st_mtime
        for entry in path.iterdir():
            try:
                newest = max(newest, entry.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        return None
    return newest


class AnalysisReportCache:
    def __init__(self, cache_dir: Path):
        self._root_dir = cache_dir / "analysis_reports"
        self.cache_dir = self._root_dir / f"v{cache_module.ANALYSIS_REPORT_CACHE_VERSION}-p{PARSER_VERSION}"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # Every analyzer of a target sees the same file snapshot, and proving a
        # large project unchanged costs about a second. The verdict is reused
        # while the recorded stats still match, so an edit during the run is
        # still noticed instead of served from the memo.
        self._manifest_verdicts: dict[ManifestIdentity, _ManifestVerdict] = {}
        # An entry is only valid for the schema version and parser release
        # that wrote it, and the key path carries both. Entries from another
        # generation are never read again, so they are removed here rather
        # than validated one by one on every construction.
        self._startup_pruned_entries = self._prune_other_generations()

    def _prune_other_generations(self) -> int:
        """Remove entries from another generation once it has gone quiet.

        A generation directory is written by whichever process selected that
        schema and parser version, so a recent write means a live writer may
        still own the entries. Directories written within the grace period are
        left for a later run; older ones are removed.
        """
        cutoff = time.time() - _FOREIGN_GENERATION_GRACE_SECONDS
        removed = 0
        for path in self._root_dir.iterdir():
            if not path.is_dir():
                # Only a versioned directory is ever read, so a payload written
                # directly under the root by an older layout is unreachable.
                if path.is_file() and cache_module._remove_file(path):
                    removed += 1
                continue
            if path == self.cache_dir:
                continue
            newest_write = _newest_generation_write(path)
            if newest_write is None or newest_write >= cutoff:
                continue
            for entry in path.iterdir():
                if entry.is_file() and cache_module._remove_file(entry):
                    removed += 1
            with suppress(OSError):
                path.rmdir()
        return removed

    def _path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.pickle"

    def _manifest_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.manifest.json"

    def _manifest_is_current(self, files: object, *, memoize: bool) -> bool:
        """Whether *files* still describes the bytes on disk.

        With ``memoize`` the verdict is reused while the recorded stats still
        match, which is what makes one warm run prove a shared manifest once
        instead of once per analyzer. The memo is only consulted where those
        stats can see a write; on a platform where the status-change instant is
        the creation instant, a same-size edit with a restored modification
        instant would otherwise reuse a verdict that is no longer true. A
        caller that must prove the bytes right now passes ``False`` and pays the
        digest check.
        """
        identity = _manifest_identity(files)
        if identity is None:
            return False
        reuse_verdict = memoize and _MANIFEST_VERDICT_MEMO_IS_SOUND
        stats: tuple[tuple[str, int, int, int], ...] | None = None
        if reuse_verdict:
            stats = _manifest_stats(identity)
            if stats is not None:
                memo = self._manifest_verdicts.get(identity)
                if memo is not None and memo.stats == stats:
                    return memo.valid

        valid = cache_module._validate_manifest(files)
        if reuse_verdict:
            if len(self._manifest_verdicts) >= _MANIFEST_VERDICT_LIMIT:
                self._manifest_verdicts.clear()
            self._manifest_verdicts[identity] = _ManifestVerdict(stats=stats or (), valid=valid)
        return valid

    def load(self, key: str) -> object | None:
        """The stored payload for *key*, or ``None`` unless it is provably current.

        The signed manifest is read and proven before the payload is
        deserialized, so a stale entry never pays the unpickle cost. The payload
        carries its own copy of the snapshot, and a copy that disagrees with the
        manifest means one of the pair was replaced: the entry is not trusted.
        """
        manifest = cache_module._load_manifest_payload(self._manifest_path(key), cache_key=key)
        if manifest is None or not self._manifest_is_current(manifest, memoize=True):
            return None

        payload = cache_module._load_pickle_payload(self._path(key))
        payload_map = cache_module._as_mapping(payload)
        if (
            payload_map is None
            or payload_map.get("version") != cache_module.ANALYSIS_REPORT_CACHE_VERSION
            or payload_map.get("cache_key") != key
            or payload_map.get("files") != manifest
        ):
            return None
        return payload

    def save(
        self,
        key: str,
        *,
        report: object,
        files: Iterable[Path],
        presented: bool = False,
        snapshot: cache_module.CacheManifest | None = None,
    ) -> bool:
        """Store *report* with the snapshot that proves it current.

        ``snapshot`` must be captured before the analysis. A file that changed
        after that snapshot makes this report describe an older revision, so
        pairing it with the new bytes would replay stale findings until the next
        edit; the write is refused instead. Without a snapshot the manifest is
        taken now.
        """
        if snapshot is None:
            manifest = cache_module._snapshot_manifest(files)
            if manifest is None:
                return False
        else:
            if not cache_module._validate_manifest(snapshot):
                return False
            manifest = snapshot

        payload: dict[str, object] = {
            "version": cache_module.ANALYSIS_REPORT_CACHE_VERSION,
            "cache_key": key,
            "report": report,
            "files": manifest,
            "presented": presented,
        }

        try:
            cache_module._save_pickle_payload(self._path(key), payload)
        except (OSError, pickle.PicklingError, TypeError, AttributeError, ValueError):
            return False

        try:
            cache_module._save_manifest_payload(self._manifest_path(key), manifest, cache_key=key)
        except OSError:
            # The payload and manifest are written in that order, so a failed
            # manifest write leaves a payload whose snapshot the next read
            # cannot prove. That is a miss, not a corrupt hit.
            return False
        return True

    def validate(self, payload: object, *, fast: bool = False) -> bool:
        payload_map = cache_module._as_mapping(payload)
        if payload_map is None or payload_map.get("version") != cache_module.ANALYSIS_REPORT_CACHE_VERSION:
            return False

        if fast:
            return "report" in payload_map

        return self._manifest_is_current(payload_map.get("files"), memoize=True)

    def clear(self, key: str) -> None:
        cache_module._remove_file(self._path(key))
        cache_module._remove_file(self._manifest_path(key))

    def drain_startup_pruned_entries(self) -> int:
        removed = self._startup_pruned_entries
        self._startup_pruned_entries = 0
        return removed
