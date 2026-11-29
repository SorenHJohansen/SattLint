# pyright: reportPrivateUsage=false
"""Cache class implementations shared by sattlint.cache."""

from __future__ import annotations

import os
import pickle
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import cast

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
    if not isinstance(files, dict) or not files:
        return None
    entries: list[tuple[str, int, int, str]] = []
    for path_str, entry in cast(dict[object, object], files).items():
        if not isinstance(path_str, str) or not isinstance(entry, tuple):
            return None
        entry_values = cast(tuple[object, ...], entry)
        if len(entry_values) != 3:
            return None
        mtime_ns, size, digest = entry_values
        if not isinstance(mtime_ns, int) or not isinstance(size, int) or not isinstance(digest, str):
            return None
        entries.append((path_str, mtime_ns, size, digest))
    entries.sort()
    return tuple(entries)


def _manifest_touched_since(manifest: cache_module.CacheManifest, threshold_ns: int) -> bool:
    """Whether any manifest entry was touched at or after ``threshold_ns``.

    ``lstat`` is deliberate: an entry replaced by a symlink is still a change.
    On POSIX the status-change instant is checked as well, so putting the
    modification instant back does not hide a write. Windows keeps the creation
    instant in ``st_ctime_ns``, so only the modification instant is usable
    there.
    """
    check_ctime = os.name == "posix"
    for path_str in manifest:
        try:
            info = Path(path_str).lstat()
        except OSError:
            return True
        if info.st_mtime_ns >= threshold_ns:
            return True
        if check_ctime and info.st_ctime_ns >= threshold_ns:
            return True
    return False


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


class ASTCache:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._startup_prune_result = self.prune_startup_entries()

    def _path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.pickle"

    def _manifest_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.manifest.json"

    def load(self, key: str) -> object | None:
        p = self._path(key)
        if not p.exists():
            return None
        payload = cache_module._load_pickle_payload(p)
        payload_map = cache_module._as_mapping(payload)
        if (
            payload_map is None
            or payload_map.get("version") != cache_module.CACHE_VERSION
            or payload_map.get("cache_key") != key
        ):
            return None
        return payload

    def has_payload(self, key: str) -> bool:
        return self._path(key).exists()

    def load_manifest(self, key: str) -> cache_module.CacheManifest | None:
        return cache_module._load_manifest_payload(self._manifest_path(key), cache_key=key)

    def has_manifest(self, key: str) -> bool:
        return self.load_manifest(key) is not None

    def has_cache_artifact(self, key: str) -> bool:
        return self.has_payload(key) and self.has_manifest(key)

    def manifest_paths(self, key: str) -> frozenset[Path]:
        manifest = self.load_manifest(key)
        if manifest is None:
            return frozenset()
        return frozenset(Path(path_str) for path_str in manifest)

    def save(
        self,
        key: str,
        *,
        project: object,
        files: Iterable[Path],
        snapshot: cache_module.CacheManifest | None = None,
        reject_if_modified_since: int | None = None,
    ) -> None:
        """Store a graph and the file snapshot that proves it current.

        ``snapshot`` must describe the bytes the parse read. A file that changed
        after that snapshot makes this graph describe an older revision, so
        pairing it with the new bytes would serve stale syntax until the next
        edit; the write is skipped instead. Without a snapshot the manifest is
        taken now, which is what a caller that cannot capture before the parse
        has always done.

        ``reject_if_modified_since`` is a nanosecond instant captured just
        before the parse began. Without parser cooperation the exact bytes the
        parser read are unavailable, so this is a cheap one-stat-per-entry
        guard instead: when any manifest file was written or metadata-touched at
        or after that instant, the graph may describe older bytes and the write
        is skipped, leaving the previous entry in place. A normal edit during
        the parse is caught, including one that keeps the size. On POSIX the
        status-change instant is checked too, so restoring the modification
        instant does not hide the write. It still misses a same-size edit whose
        modification instant is deliberately restored on a platform where the
        status-change instant is creation time (Windows), a change whose recorded
        instant lands below the captured instant because the filesystem samples
        a coarser clock than ``time.time_ns()``, and a file that is neither a
        manifest entry nor covered by a manifest directory entry. The parser's
        own per-file cache remains exact for its own entries because it
        verifies them against the source bytes.
        """
        if snapshot is None:
            manifest = cache_module._snapshot_manifest(files)
            if manifest is None:
                return
        else:
            if not cache_module._validate_manifest(snapshot):
                return
            manifest = snapshot

        if reject_if_modified_since is not None and _manifest_touched_since(manifest, reject_if_modified_since):
            return

        payload: dict[str, object] = {
            "version": cache_module.CACHE_VERSION,
            "cache_key": key,
            "project": project,
        }

        # The payload is the data; the manifest is what makes it trusted. Write
        # the payload first, so a failed write leaves the previous manifest
        # paired with the previous payload instead of blessing a stale one.
        cache_module._save_pickle_payload(self._path(key), payload)
        cache_module._save_manifest_payload(self._manifest_path(key), manifest, cache_key=key)
        self._prune_after_save()

    def _prune_after_save(self) -> None:
        """Enforce the payload budget after a write, best effort.

        The budget was otherwise applied only at startup and by an explicit
        prune, so one long run could write every target's graph without ever
        looking at the limit. The entry is already durable, so a prune failure
        must not fail the save.
        """
        try:
            self.prune_over_budget_entries()
        except OSError:
            return

    def load_validated(self, key: str) -> object | None:
        manifest = self.load_manifest(key)
        if manifest is None:
            return None

        # Validate the file snapshot before unpickling: a stale entry must not
        # pay the deserialization cost only to be thrown away.
        if not cache_module._validate_manifest(manifest):
            return None

        return self.load(key)

    def prune_startup_entries(self) -> cache_module.CachePruneResult:
        removed_payloads = 0
        removed_manifests = 0
        payload_stems: set[str] = set()

        for payload_path in self.cache_dir.glob("*.pickle"):
            payload_stems.add(payload_path.stem)
            manifest_path = self._manifest_path(payload_path.stem)
            # Construction runs on every invocation, so this pass only checks
            # that a manifest is present and shaped like one of ours. Verifying
            # every signature and snapshot here made starting a run read the
            # whole cache; the keyed read is where a manifest is trusted.
            manifest_valid = cache_module._manifest_has_expected_shape(manifest_path)

            if manifest_valid:
                continue

            if cache_module._remove_file(payload_path):
                removed_payloads += 1
            if manifest_path.exists() and cache_module._remove_file(manifest_path):
                removed_manifests += 1

        for manifest_path in self.cache_dir.glob("*.manifest.json"):
            if manifest_path.name[: -len(".manifest.json")] in payload_stems:
                continue
            if cache_module._remove_file(manifest_path):
                removed_manifests += 1

        for temp_path in self.cache_dir.glob("*.tmp"):
            cache_module._remove_file(temp_path)

        return cache_module.CachePruneResult(
            ast_payload_entries=removed_payloads,
            ast_manifest_entries=removed_manifests,
        )

    def prune_stale_entries(self) -> cache_module.CachePruneResult:
        removed_payloads = 0
        removed_manifests = 0
        payload_stems: set[str] = set()

        for payload_path in self.cache_dir.glob("*.pickle"):
            payload_stems.add(payload_path.stem)
            manifest_path = self._manifest_path(payload_path.stem)
            payload = cache_module._load_pickle_payload(payload_path)
            payload_map = cache_module._as_mapping(payload)
            manifest = (
                cache_module._load_manifest_payload(manifest_path, cache_key=payload_path.stem)
                if manifest_path.exists()
                else None
            )
            payload_valid = payload_map is not None and payload_map.get("version") == cache_module.CACHE_VERSION
            manifest_valid = manifest is not None

            if payload_valid and manifest_valid:
                continue

            if cache_module._remove_file(payload_path):
                removed_payloads += 1
            if manifest_path.exists() and cache_module._remove_file(manifest_path):
                removed_manifests += 1

        for manifest_path in self.cache_dir.glob("*.manifest.json"):
            if manifest_path.name[: -len(".manifest.json")] in payload_stems:
                continue
            if cache_module._remove_file(manifest_path):
                removed_manifests += 1

        for temp_path in self.cache_dir.glob("*.tmp"):
            cache_module._remove_file(temp_path)

        return cache_module.CachePruneResult(
            ast_payload_entries=removed_payloads,
            ast_manifest_entries=removed_manifests,
        )

    def prune_over_budget_entries(self, *, now: float | None = None) -> cache_module.CachePruneResult:
        """Drop the least recently used entries once the family exceeds its budget."""
        payload_paths = sorted(self.cache_dir.glob("*.pickle"))
        over_budget = cache_module.payloads_over_budget(
            payload_paths,
            time.time() if now is None else now,
        )
        removed_payloads = 0
        removed_manifests = 0
        for payload_path in over_budget:
            if not cache_module._remove_file(payload_path):
                continue
            removed_payloads += 1
            manifest_path = self._manifest_path(payload_path.stem)
            if manifest_path.exists() and cache_module._remove_file(manifest_path):
                removed_manifests += 1
        return cache_module.CachePruneResult(
            ast_payload_entries=removed_payloads,
            ast_manifest_entries=removed_manifests,
        )

    def drain_startup_prune_result(self) -> cache_module.CachePruneResult:
        result = self._startup_prune_result
        self._startup_prune_result = cache_module.CachePruneResult()
        return result

    def clear(self, key: str) -> None:
        # A concurrent pruner may remove either file first; clearing is
        # best-effort and must not raise into the caller's action.
        cache_module._remove_file(self._path(key))
        cache_module._remove_file(self._manifest_path(key))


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

    def clear_all(self) -> int:
        removed = 0
        for path in self.cache_dir.glob("*.pickle"):
            try:
                path.unlink()
            except OSError:
                continue
            removed += 1
        for manifest_path in self.cache_dir.glob("*.manifest.json"):
            cache_module._remove_file(manifest_path)
        return removed

    def prune_stale_entries(self) -> int:
        removed = 0
        payload_stems: set[str] = set()
        for path in self.cache_dir.glob("*.pickle"):
            payload_stems.add(path.stem)
            manifest_path = self._manifest_path(path.stem)
            payload = cache_module._load_pickle_payload(path)
            if self.validate(payload, fast=True) and cache_module._manifest_has_expected_shape(manifest_path):
                continue
            if cache_module._remove_file(path):
                removed += 1
            cache_module._remove_file(manifest_path)
        for manifest_path in self.cache_dir.glob("*.manifest.json"):
            if manifest_path.name[: -len(".manifest.json")] in payload_stems:
                continue
            cache_module._remove_file(manifest_path)
        for temp_path in self.cache_dir.glob("*.tmp"):
            cache_module._remove_file(temp_path)
        return removed

    def drain_startup_pruned_entries(self) -> int:
        removed = self._startup_pruned_entries
        self._startup_pruned_entries = 0
        return removed
