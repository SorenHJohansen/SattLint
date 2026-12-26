# pyright: reportPrivateUsage=false
"""Analysis report cache implementation for sattlint.cache."""

from __future__ import annotations

import os
import pickle
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .. import cache as cache_module
from ..core.instrumentation import record_report_probe

#: How many manifest verdicts one cache instance remembers. A run has one
#: manifest per project target, so a small bound covers it while a long-lived
#: UI process cannot grow the memo with every configuration it has seen.
_MANIFEST_VERDICT_LIMIT = 64

#: A cache key names one file inside the generation directory. Generated report
#: keys are ``r1.<token>.<token>.<digest>`` (reserved metadata entries share
#: that shape); test and tooling keys use plain ASCII names. Anything that could
#: escape the directory or break the signed string comparison is refused.
_CACHE_KEY_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")
_MANIFEST_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")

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


def _cache_files_are_quiet(paths: Sequence[Path], cutoff: float) -> bool:
    """Whether every existing path was last written before *cutoff*.

    A missing path is skipped: a live writer may have already replaced or
    removed one half of a pair, and the pruner can still clean what remains.
    """
    for path in paths:
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified >= cutoff:
            return False
    return True


class AnalysisReportCache:
    def __init__(self, cache_dir: Path):
        self._root_dir = cache_dir / "analysis_reports"
        self.cache_dir = self._root_dir / cache_module.analysis_report_cache_generation()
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

    def prune_stale_analyzers(self, analyzer_versions: Mapping[str, str | None]) -> int:
        """Remove entries for unreachable analyzer families or versions.

        The caller supplies every active report family, including reserved
        metadata entries, with its version marker. A structured report key whose
        family is absent, or whose version token differs, belongs to an analyzer
        that is no longer enabled or whose behavior changed. Only entries written
        before another build may still be reading them are removed. The pass is
        best effort: an unavailable cache directory removes nothing.
        """
        active_families: dict[str, str] = {}
        for analyzer_key, analyzer_version in analyzer_versions.items():
            tokens = cache_module._analysis_report_family_tokens(analyzer_key, analyzer_version)
            active_families[tokens.family] = tokens.version
        try:
            entries = tuple(self.cache_dir.iterdir())
        except OSError:
            return 0
        stale_keys: set[str] = set()
        for path in entries:
            name = path.name
            if name.endswith(".pickle"):
                key = name[: -len(".pickle")]
            elif name.endswith(".manifest.json"):
                key = name[: -len(".manifest.json")]
            else:
                continue
            tokens = cache_module._analysis_report_cache_key_tokens(key)
            if tokens is None:
                continue
            if active_families.get(tokens.family) == tokens.version:
                continue
            stale_keys.add(key)
        cutoff = time.time() - _FOREIGN_GENERATION_GRACE_SECONDS
        removed = 0
        for key in stale_keys:
            paths = (self._path(key), self._manifest_path(key))
            if not _cache_files_are_quiet(paths, cutoff):
                continue
            for path in paths:
                if cache_module._remove_file(path):
                    removed += 1
        return removed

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

    def _load_validated_payload(self, key: str, manifest: cache_module.CacheManifest) -> object | None:
        """The payload for *key* when it belongs to *manifest*, else ``None``."""
        payload = cache_module._load_pickle_payload(self._path(key))
        payload_map = cache_module._as_mapping(payload)
        if (
            payload_map is None
            or payload_map.get("version") != cache_module.ANALYSIS_REPORT_CACHE_VERSION
            or payload_map.get("cache_key") != key
            or payload_map.get("manifest_digest") != cache_module.manifest_digest(manifest)
        ):
            return None
        return payload

    def load(self, key: str) -> object | None:
        """The stored payload for *key*, or ``None`` unless it is provably current.

        The signed manifest is read and proven before the payload is
        deserialized, so a stale entry never pays the unpickle cost. The payload
        carries the cache key and a compact digest of the manifest snapshot,
        never a second copy of the manifest. A digest or key that disagrees with
        the signed manifest means one of the pair was replaced: the entry is not
        trusted.
        """
        record_report_probe()
        if not cache_module._regular_cache_entry_is_available(self._manifest_path(key)):
            return None
        if not cache_module._regular_cache_entry_is_available(self._path(key)):
            return None
        manifest = cache_module._load_manifest_payload(self._manifest_path(key), cache_key=key)
        if manifest is None or not self._manifest_is_current(manifest, memoize=True):
            return None

        return self._load_validated_payload(key, manifest)

    def load_many_if_current(self, keys: Sequence[str]) -> dict[str, object] | None:
        """Load every key only when all of them are present and current.

        Every manifest and payload file is checked for availability first, then
        each manifest is read and verified. Entries that share one manifest
        identity are validated once as a group, so a warm target pays one
        manifest proof regardless of how many analyzer reports it holds. A
        missing or stale entry costs no unpickle for its siblings, while the
        returned payloads still pass the same manifest, key, version, and
        digest checks as :meth:`load`.
        """
        if not keys:
            return {}
        for key in keys:
            record_report_probe()
            if not cache_module._regular_cache_entry_is_available(self._manifest_path(key)):
                return None
            if not cache_module._regular_cache_entry_is_available(self._path(key)):
                return None
        loaded: list[tuple[str, cache_module.CacheManifest, ManifestIdentity]] = []
        for key in keys:
            manifest = cache_module._load_manifest_payload(self._manifest_path(key), cache_key=key)
            if manifest is None:
                return None
            identity = _manifest_identity(manifest)
            if identity is None:
                return None
            loaded.append((key, manifest, identity))
        grouped: dict[ManifestIdentity, list[tuple[str, cache_module.CacheManifest]]] = {}
        for key, manifest, identity in loaded:
            grouped.setdefault(identity, []).append((key, manifest))
        for entries in grouped.values():
            manifest = entries[0][1]
            if not self._manifest_is_current(manifest, memoize=True):
                return None
        payloads: dict[str, object] = {}
        for key, manifest, _identity in loaded:
            payload = self._load_validated_payload(key, manifest)
            if payload is None:
                return None
            payloads[key] = payload
        return payloads

    @staticmethod
    def _snapshot_is_current(
        snapshot: cache_module.CacheManifest | cache_module.ManifestSnapshot,
    ) -> tuple[cache_module.CacheManifest, bool]:
        """The manifest and whether it is proven current without re-hashing.

        A plain manifest carries no captured stats, so it is validated by
        hashing every file as before. A captured snapshot is proven by its
        recorded stats on a platform where the status-change instant observes
        writes; every other platform falls back to hashing the manifest.
        """
        if isinstance(snapshot, cache_module.ManifestSnapshot):
            if _MANIFEST_VERDICT_MEMO_IS_SOUND and cache_module.manifest_snapshot_still_current(snapshot):
                return snapshot.manifest, True
            return snapshot.manifest, False
        return snapshot, False

    def save(
        self,
        key: str,
        *,
        report: object,
        files: Iterable[Path],
        presented: bool = False,
        snapshot: cache_module.CacheManifest | cache_module.ManifestSnapshot | None = None,
    ) -> bool:
        """Store *report* with the snapshot that proves it current.

        ``snapshot`` must be captured before the analysis. A file that changed
        after that snapshot makes this report describe an older revision, so
        pairing it with the new bytes would replay stale findings until the next
        edit; the write is refused instead. Without a snapshot the manifest is
        taken now. A :class:`ManifestSnapshot` carries the stated proof captured
        with the manifest, so an unchanged tree is not hashed twice; a plain
        manifest and every platform without an observable status-change instant
        still verify the bytes before writing.
        """
        if snapshot is None:
            captured = cache_module.capture_manifest_snapshot(files)
            if captured is None:
                return False
            manifest = captured.manifest
        else:
            manifest, proven = self._snapshot_is_current(snapshot)
            if not proven:
                # The captured stats moved while the work ran: the files no
                # longer describe the manifest, so refuse the write instead of
                # blessing an older result with newer bytes.
                if (
                    isinstance(snapshot, cache_module.ManifestSnapshot)
                    and _MANIFEST_VERDICT_MEMO_IS_SOUND
                    and not cache_module.manifest_snapshot_still_current(snapshot)
                ):
                    return False
                if not cache_module._validate_manifest(manifest):
                    return False

        payload: dict[str, object] = {
            "version": cache_module.ANALYSIS_REPORT_CACHE_VERSION,
            "cache_key": key,
            "report": report,
            "manifest_digest": cache_module.manifest_digest(manifest),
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

    def save_if_changed(
        self,
        key: str,
        *,
        report: object,
        files: Iterable[Path],
        presented: bool = False,
        snapshot: cache_module.CacheManifest | cache_module.ManifestSnapshot | None = None,
    ) -> bool:
        """Store *report* unless the proven-current entry already holds it.

        Metadata entries such as a target presentation or completeness record
        are rewritten on every full-path run. When the existing entry is current
        and already stores the same value, skipping the write avoids another
        snapshot hash and atomic replace.
        """
        existing = self.load(key)
        existing_map = cache_module._as_mapping(existing)
        if (
            existing_map is not None
            and existing_map.get("report") == report
            and bool(existing_map.get("presented")) == presented
        ):
            return True
        return self.save(key, report=report, files=files, presented=presented, snapshot=snapshot)

    def validate(self, payload: object, *, fast: bool = False) -> bool:
        record_report_probe()
        payload_map = cache_module._as_mapping(payload)
        if payload_map is None or payload_map.get("version") != cache_module.ANALYSIS_REPORT_CACHE_VERSION:
            return False

        if fast:
            return "report" in payload_map

        cache_key = payload_map.get("cache_key")
        manifest_digest = payload_map.get("manifest_digest")
        if (
            not isinstance(cache_key, str)
            or not isinstance(manifest_digest, str)
            or _CACHE_KEY_VALUE_PATTERN.fullmatch(cache_key) is None
            or _MANIFEST_DIGEST_PATTERN.fullmatch(manifest_digest) is None
        ):
            return False
        manifest = cache_module._load_manifest_payload(self._manifest_path(cache_key), cache_key=cache_key)
        if manifest is None or not cache_module.hmac.compare_digest(
            manifest_digest, cache_module.manifest_digest(manifest)
        ):
            return False
        return self._manifest_is_current(manifest, memoize=True)

    def clear(self, key: str) -> None:
        cache_module._remove_file(self._path(key))
        cache_module._remove_file(self._manifest_path(key))

    def drain_startup_pruned_entries(self) -> int:
        removed = self._startup_pruned_entries
        self._startup_pruned_entries = 0
        return removed
