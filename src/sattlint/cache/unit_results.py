# pyright: reportPrivateUsage=false
"""Per-unit analyzer result cache.

A peer to :class:`~sattlint.cache.classes.AnalysisReportCache`. Where the
report cache stores one entry per analyzer per target, the unit result cache
stores one entry per analyzer per unit, keyed on the parser's snapshot
digests. A warm fresh process can then skip an analyzer for units whose
inputs have not changed since the entry was written.

Entries use the same signed-envelope, restricted-unpickler, atomic-write, and
owner-only discipline as the report cache. The cache directory layout mirrors
:func:`~sattlint.cache.analysis_report_cache_generation`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .. import cache as cache_module
from .. import parser_api
from ..analyzers.framework import AnalyzerInputArtifact, AnalyzerInputScope, AnalyzerSpec
from ..config.analysis import (
    DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
)
from ..findings.analysis import AnalysisFinding
from ..models.severity import Severity
from ..types import JsonValue

__all__ = [
    "UNIT_RESULT_CACHE_VERSION",
    "UNIT_RESULT_KEY_SCHEMA",
    "UNIT_RESULT_MODEL_VERSION",
    "CachedFinding",
    "UnitResultCache",
    "UnitResultRecord",
    "compute_unit_result_cache_key",
    "unit_result_cache_generation",
]

#: Cache layout version. Bump when the directory structure changes.
UNIT_RESULT_CACHE_VERSION = 1
#: Key payload schema version. Bump when the key inputs or their encoding change.
UNIT_RESULT_KEY_SCHEMA = 1
#: Cached record shape version. Bump when UnitResultRecord gains, loses, or
#: reorders a field.
UNIT_RESULT_MODEL_VERSION = 1

_UNIT_RESULT_CACHE_MAGIC = b"SATTLINT-UNIT-RESULT-V1\n"


@dataclass(frozen=True, slots=True)
class CachedFinding:
    """A restricted, pickle-safe projection of :class:`AnalysisFinding`.

    Only serializable fields are kept: no live AST node references, no object
    IDs. The projection round-trips through ``to_dict``/``from_dict`` so a
    cached finding is byte-identical to the finding the analyzer produced.
    """

    kind: str
    message: str
    module_path: tuple[str, ...] = ()
    rule_id: str | None = None
    severity: Severity | None = None
    explanation: str | None = None
    suggestion: str | None = None
    file: str | None = None
    line: int | None = None
    column: int | None = None
    end_line: int | None = None
    data: Mapping[str, JsonValue] = field(default_factory=lambda: {})

    @classmethod
    def from_finding(cls, finding: AnalysisFinding) -> CachedFinding:
        return cls(
            kind=finding.kind,
            message=finding.message,
            module_path=finding.module_path,
            rule_id=finding.rule_id,
            severity=finding.severity,
            explanation=finding.explanation,
            suggestion=finding.suggestion,
            file=finding.file,
            line=finding.line,
            column=finding.column,
            end_line=finding.end_line,
            data=dict(finding.data),
        )

    def to_finding(self) -> AnalysisFinding:
        return AnalysisFinding(
            kind=self.kind,
            message=self.message,
            module_path=self.module_path,
            rule_id=self.rule_id,
            severity=self.severity,
            explanation=self.explanation,
            suggestion=self.suggestion,
            file=self.file,
            line=self.line,
            column=self.column,
            end_line=self.end_line,
            data=dict(self.data),
        )


@dataclass(frozen=True, slots=True)
class UnitResultRecord:
    """One analyzer's cached result for one unit."""

    key_digest: str  # the entry digest (self-check)
    analyzer_key: str
    unit_key: str  # canonical unit key
    findings: tuple[CachedFinding, ...]
    shared_facts: Mapping[str, JsonValue]  # serializable shared facts for aggregation
    record_schema_version: int
    written_at_ns: int


def unit_result_cache_generation() -> str:
    """The directory name for the active unit-result generation."""
    return (
        f"v{UNIT_RESULT_CACHE_VERSION}"
        f"-s{UNIT_RESULT_KEY_SCHEMA}"
        f"-m{UNIT_RESULT_MODEL_VERSION}"
        f"-f{cache_module.CACHE_FOUNDATION_VERSION}"
        f"-p{parser_api.PARSER_VERSION}"
    )


def _settings_fingerprint(settings: object) -> str:
    """Stable JSON fingerprint of analyzer settings, matching the report cache."""
    if settings is None:
        return ""
    try:
        return json.dumps(settings, sort_keys=True, default=repr, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(settings)


def compute_unit_result_cache_key(
    spec: AnalyzerSpec,
    *,
    unit_snapshot_digest: str,
    referenced_boundary_digest: str | None = None,
    sidecar_digest: str | None = None,
    graphics_digest: str | None = None,
    distribution_digest: str | None = None,
    icf_digest: str | None = None,
    invocation_path_digest: str | None = None,
    analyzer_settings: object = None,
    parser_snapshot_schema: int = 0,
) -> str:
    """Derive the per-unit result cache entry digest.

    The digest is a SHA-256 over a canonical JSON payload. Only the artifacts
    the analyzer declares in ``input_artifacts`` are included, so an edit to
    an artifact the analyzer does not read does not invalidate its entries.
    """
    payload: dict[str, object] = {
        "schema": UNIT_RESULT_KEY_SCHEMA,
        "model": UNIT_RESULT_MODEL_VERSION,
        "foundation": cache_module.CACHE_FOUNDATION_VERSION,
        "parser": parser_api.PARSER_VERSION,
        "parser_snapshot_schema": parser_snapshot_schema,
        "analyzer": spec.key,
        "analyzer_version": spec.version,
        "analyzer_result_version": spec.result_cache_version,
        "analyzer_settings": _settings_fingerprint(analyzer_settings),
        "input_scope": spec.input_scope.value,
        "unit_snapshot_digest": unit_snapshot_digest,
    }
    artifacts = set(spec.input_artifacts)
    # The referenced boundary is included for CLOSURE and broader scopes.
    if spec.input_scope in (AnalyzerInputScope.CLOSURE, AnalyzerInputScope.TARGET_GRAPH, AnalyzerInputScope.PROJECT):
        payload["referenced_boundary_digest"] = referenced_boundary_digest
    if AnalyzerInputArtifact.SIDECAR in artifacts:
        payload["sidecar_digest"] = sidecar_digest
    if AnalyzerInputArtifact.GRAPHICS in artifacts:
        payload["graphics_digest"] = graphics_digest
    if AnalyzerInputArtifact.DISTRIBUTION in artifacts:
        payload["distribution_digest"] = distribution_digest
    if AnalyzerInputArtifact.ICF in artifacts:
        payload["icf_digest"] = icf_digest
    if AnalyzerInputArtifact.INVOCATION_PATHS in artifacts:
        payload["invocation_path_digest"] = invocation_path_digest
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=repr)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class UnitResultCache:
    """Per-unit analyzer result cache with signed, atomic entries.

    Directory layout::

        <cache_dir>/unit-results/
          v<VERSION>-s<SCHEMA>-m<MODEL>-f<FOUNDATION>-p<PARSER>/
            <analyzer_key>/
              <unit_key_digest>.<entry_digest>.pickle

    When ``read_only`` is true the cache opens for reading only: no
    directories are created, ``save`` and ``clear_analyzer`` are no-ops, no
    eviction runs, and no HMAC key is created. If the key file does not exist
    every entry is a miss because signatures cannot be verified.

    Eviction (design section 8.1) runs in four strategies:

    - **Orphan pruning**: generation directories whose name does not match the
      current generation are removed on cache open, by directory name prefix
      only, never by decoding payloads.
    - **Age bound**: entries whose file modification time is older than
      ``max_age_seconds`` are removed on cache open.
    - **Size bound**: after each save, when the generation directory exceeds
      ``max_size_bytes``, entries are removed least-recently-written first
      (by file mtime, which tracks ``written_at_ns`` because entries are
      written once and never modified) until the directory is under the bound.
    - **Removed-unit pruning**: :meth:`prune_removed_units` removes entries
      whose ``unit_key`` is not in the current project. The caller invokes it
      during the save phase of a run.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        read_only: bool = False,
        max_size_bytes: int = DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
        max_age_seconds: int = DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    ) -> None:
        self._read_only = read_only
        self._max_size_bytes = max_size_bytes
        self._max_age_seconds = max_age_seconds
        self._root_dir = cache_dir / "unit-results"
        self.cache_dir = self._root_dir / unit_result_cache_generation()
        self._hits = 0
        self._misses = 0
        self._corrupt_records = 0
        self._evicted_records = 0
        if not read_only:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._prune_orphaned_generations()
            self._prune_by_age()

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def hits(self) -> int:
        return self._hits

    @property
    def misses(self) -> int:
        return self._misses

    @property
    def corrupt_records(self) -> int:
        return self._corrupt_records

    @property
    def evicted_records(self) -> int:
        """Entries removed by eviction since this cache was opened."""
        return self._evicted_records

    def _analyzer_dir(self, analyzer_key: str) -> Path:
        return self.cache_dir / analyzer_key

    def _entry_path(self, analyzer_key: str, unit_key_digest: str, entry_digest: str) -> Path:
        return self._analyzer_dir(analyzer_key) / f"{unit_key_digest}.{entry_digest}.pickle"

    # ------------------------------------------------------------------
    # Eviction (design section 8.1)
    # ------------------------------------------------------------------

    def _prune_orphaned_generations(self) -> int:
        """Remove generation directories that do not match the current generation.

        Pruning is by directory name prefix only, never by decoding payloads.
        A directory under ``unit-results/`` whose name differs from
        :func:`unit_result_cache_generation` belongs to an older parser,
        foundation, or schema version and can never be read by this build.
        """
        current = unit_result_cache_generation()
        removed = 0
        try:
            children = tuple(self._root_dir.iterdir())
        except OSError:
            return 0
        for child in children:
            if child.name == current:
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            try:
                shutil.rmtree(child)
                removed += 1
            except OSError:
                continue
        self._evicted_records += removed
        return removed

    def _iter_entry_files(self) -> list[tuple[Path, int, int]]:
        """All ``.pickle`` entry files as ``(path, mtime_ns, size)`` tuples.

        Unreadable entries are skipped. The mtime is the LRU ordering key: an
        entry is written once atomically and never modified, so file mtime
        tracks the record's ``written_at_ns`` without decoding any payload.
        """
        entries: list[tuple[Path, int, int]] = []
        try:
            analyzer_dirs = tuple(self.cache_dir.iterdir())
        except OSError:
            return entries
        for analyzer_dir in analyzer_dirs:
            try:
                if not analyzer_dir.is_dir():
                    continue
                files = tuple(analyzer_dir.iterdir())
            except OSError:
                continue
            for path in files:
                if path.suffix != ".pickle":
                    continue
                try:
                    info = path.stat()
                except OSError:
                    continue
                entries.append((path, info.st_mtime_ns, info.st_size))
        return entries

    def _prune_by_age(self) -> int:
        """Remove entries older than ``max_age_seconds``, by file mtime."""
        if self._max_age_seconds <= 0:
            return 0
        cutoff_ns = time.time_ns() - self._max_age_seconds * 1_000_000_000
        removed = 0
        for path, mtime_ns, _size in self._iter_entry_files():
            if mtime_ns >= cutoff_ns:
                continue
            if cache_module._remove_file(path):
                removed += 1
        self._evicted_records += removed
        return removed

    def _enforce_size_bound(self) -> int:
        """Remove least-recently-written entries until under ``max_size_bytes``.

        Entries are sorted by file mtime ascending (oldest first) and removed
        until the total size of the remaining entries is within the bound.
        """
        if self._max_size_bytes <= 0:
            return 0
        entries = self._iter_entry_files()
        total = sum(size for _path, _mtime, size in entries)
        if total <= self._max_size_bytes:
            return 0
        entries.sort(key=lambda item: item[1])
        removed = 0
        for path, _mtime, size in entries:
            if total <= self._max_size_bytes:
                break
            if cache_module._remove_file(path):
                total -= size
                removed += 1
        self._evicted_records += removed
        return removed

    def prune_removed_units(self, current_unit_keys: Collection[str]) -> int:
        """Remove entries whose ``unit_key`` is not in ``current_unit_keys``.

        Called during the save phase of a run with the set of unit keys that
        exist in the current project. Each entry's record is decoded to read
        its ``unit_key``; an entry that cannot be decoded is left in place (it
        will miss on load and be overwritten on the next save for that key).
        Returns the count removed. No-op in read-only mode.
        """
        if self._read_only:
            return 0
        active = set(current_unit_keys)
        removed = 0
        try:
            analyzer_dirs = tuple(self.cache_dir.iterdir())
        except OSError:
            return 0
        for analyzer_dir in analyzer_dirs:
            try:
                if not analyzer_dir.is_dir():
                    continue
                files = tuple(analyzer_dir.iterdir())
            except OSError:
                continue
            for path in files:
                if path.suffix != ".pickle":
                    continue
                payload = cache_module._load_pickle_payload(path)
                if not isinstance(payload, UnitResultRecord):
                    continue
                if payload.unit_key in active:
                    continue
                if cache_module._remove_file(path):
                    removed += 1
        self._evicted_records += removed
        return removed

    # ------------------------------------------------------------------
    # Load / save / clear
    # ------------------------------------------------------------------

    def load(
        self,
        spec: AnalyzerSpec,
        *,
        unit_key: str,
        unit_snapshot_digest: str,
        entry_digest: str,
    ) -> UnitResultRecord | None:
        """Load the cached record for one unit, or ``None`` on any miss.

        Every failure mode (missing file, bad signature, bad magic, unpickling
        error, key digest mismatch) is a cache miss, never an error.
        """
        path = self._entry_path(spec.key, unit_snapshot_digest, entry_digest)
        payload = cache_module._load_pickle_payload(path)
        if payload is None:
            self._misses += 1
            return None
        if not isinstance(payload, UnitResultRecord):
            self._misses += 1
            self._corrupt_records += 1
            return None
        if payload.key_digest != entry_digest:
            self._misses += 1
            self._corrupt_records += 1
            return None
        if payload.analyzer_key != spec.key or payload.unit_key != unit_key:
            self._misses += 1
            self._corrupt_records += 1
            return None
        if payload.record_schema_version != UNIT_RESULT_MODEL_VERSION:
            self._misses += 1
            return None
        self._hits += 1
        return payload

    def save(
        self,
        spec: AnalyzerSpec,
        *,
        unit_key: str,
        unit_snapshot_digest: str,
        entry_digest: str,
        findings: Sequence[AnalysisFinding],
        shared_facts: Mapping[str, JsonValue] | None = None,
    ) -> bool:
        """Store one unit's analyzer result atomically.

        Returns ``True`` when the entry was written, ``False`` when the write
        was refused (for example the payload exceeded the read ceiling, or the
        cache is in read-only mode). After a successful write the size bound
        is enforced: when the generation directory exceeds ``max_size_bytes``,
        least-recently-written entries are pruned until it is under the bound.
        """
        if self._read_only:
            return False
        record = UnitResultRecord(
            key_digest=entry_digest,
            analyzer_key=spec.key,
            unit_key=unit_key,
            findings=tuple(CachedFinding.from_finding(f) for f in findings),
            shared_facts=dict(shared_facts or {}),
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=time.time_ns(),
        )
        analyzer_dir = self._analyzer_dir(spec.key)
        try:
            analyzer_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        path = self._entry_path(spec.key, unit_snapshot_digest, entry_digest)
        try:
            cache_module._save_pickle_payload(path, record)
        except (OSError, ValueError, TypeError, AttributeError):
            return False
        self._enforce_size_bound()
        return True

    def clear_analyzer(self, analyzer_key: str) -> int:
        """Remove all entries for one analyzer. Returns the count removed."""
        if self._read_only:
            return 0
        analyzer_dir = self._analyzer_dir(analyzer_key)
        removed = 0
        try:
            entries = tuple(analyzer_dir.iterdir())
        except OSError:
            return 0
        for path in entries:
            if path.is_file() and cache_module._remove_file(path):
                removed += 1
        return removed
