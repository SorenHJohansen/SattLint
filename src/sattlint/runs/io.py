"""Run-history persistence (JSON records under the cache dir)."""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .. import cache as cache_module
from ..cache.decoding import as_int, as_json_array, as_json_object, as_mapping, as_str
from ..types import JsonObject, JsonValue
from .paths import project_path_key as _project_path_key
from .paths import same_project_path as _same_project_path
from .types import (
    RUN_RECORD_SCHEMA_VERSION,
    RunAnalyzerRecord,
    RunRecord,
    RunScan,
    RunSummary,
    RunTargetRecord,
    SkippedRun,
)

DEFAULT_RUN_HISTORY_LIMIT = 50

#: Record schemas this build can read. Schema 1 predates the project-level
#: analyzer bucket and the truncation and failure fields; all of those are
#: additive, so a schema-1 record loads through the same field reader.
_READABLE_SCHEMA_VERSIONS = frozenset({1, RUN_RECORD_SCHEMA_VERSION})

#: A stored record must carry these fields. Without them a truncated file
#: would parse as a successful run with no findings.
_REQUIRED_RUN_TEXT_FIELDS = ("run_id", "started_at", "finished_at")

#: A record may carry these lists of objects; every element must be an object.
#: A surviving array whose elements did not would decode to an empty bucket and
#: hide the loss, so it is rejected rather than dropped.
_RUN_OBJECT_LIST_FIELDS = ("targets", "project_analyzers", "failures")

#: Buckets nested inside a target, analyzer, or module record. A loss at any
#: level hides findings just as effectively as a loss at the top level.
_NESTED_OBJECT_LIST_FIELDS = ("analyzers", "findings", "children", "phase_timings_ms")
_RUN_MAPPING_FIELDS = ("module",)
_MAX_BUCKET_DEPTH = 64

RUN_RECORD_MAX_BYTES = 8 * 1024 * 1024

_RUN_JSON_SUFFIX = ".json"
_SUMMARY_SUFFIX = ".summary"
#: A per-run sidecar holding the finding keys the user acknowledged. It is
#: separate from the record so acknowledging never rewrites stored findings.
_ACKNOWLEDGED_SUFFIX = ".acknowledged"
# A run id names a file inside the runs directory, so it is a single path
# segment: no separators, no leading dot, no traversal.
_RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def get_runs_dir() -> Path:
    return cache_module.get_cache_dir() / "runs"


def runs_dir_location() -> Path:
    """The run-history directory path without creating it."""
    return cache_module.cache_dir_location() / "runs"


def get_runs_dir_or_none() -> Path | None:
    """The run-history directory, or ``None`` when the cache is unusable."""
    cache_dir = cache_module.get_cache_dir_or_none()
    return None if cache_dir is None else cache_dir / "runs"


def _is_valid_run_id(run_id: str) -> bool:
    return _RUN_ID_PATTERN.fullmatch(run_id) is not None


def _run_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / f"{run_id}{_RUN_JSON_SUFFIX}"


def _summary_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / f"{run_id}{_SUMMARY_SUFFIX}"


def _acknowledged_path(runs_dir: Path, run_id: str) -> Path:
    return runs_dir / f"{run_id}{_ACKNOWLEDGED_SUFFIX}"


def _generate_run_id() -> str:
    """A sortable run id that stays unique when the clock repeats.

    The microsecond timestamp alone collides on a stepped or frozen clock, so a
    short random suffix keeps two runs in the same microsecond apart.
    """
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:6]}"


#: The order key for one stored run. A persisted sequence is the write order, so
#: a clock that steps backwards cannot move a new run below an older one. A
#: record written before the sequence existed falls back to its run id, whose
#: timestamp prefix is the ordering that build used. Sequenced records sort
#: above legacy ones, which keeps a new run at the head of the list after an
#: upgrade and keeps retention from cutting it.
def _run_order_key(*, sequence: int, run_id: str) -> tuple[int, int, str]:
    return (1 if sequence > 0 else 0, sequence, run_id)


def _next_sequence(runs_dir: Path) -> int:
    """The write-order value for a run saved now.

    The highest sequence already on disk is the newest record, so one above it
    is the new newest even when the wall clock stepped backwards. Sidecars are
    the cheap source; a record without one is parsed so a missing sidecar cannot
    make two runs share a write order.
    """
    highest = 0
    sidecar_ids: set[str] = set()
    record_paths: list[tuple[Path, str]] = []
    for path in runs_dir.iterdir():
        name = path.name
        if name.endswith(_SUMMARY_SUFFIX):
            run_id = name[: -len(_SUMMARY_SUFFIX)]
            summary = _read_summary_sidecar(runs_dir, run_id)
            if summary is not None:
                sidecar_ids.add(run_id)
                highest = max(highest, summary.sequence)
        elif name.endswith(_RUN_JSON_SUFFIX):
            record_paths.append((path, name[: -len(_RUN_JSON_SUFFIX)]))
    for path, run_id in record_paths:
        if run_id in sidecar_ids:
            continue
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            highest = max(highest, record.sequence)
    return highest + 1


def _join_truncation_notes(existing: str | None, notes: list[str]) -> str | None:
    parts = [existing] if existing else []
    parts.extend(notes)
    return "; ".join(parts) if parts else None


def _serialized_text(payload: object) -> str:
    """Serialize *payload* exactly as the run store writes it.

    The writer and the size check share this function so the cap counts bytes,
    not characters. ``ensure_ascii`` keeps the text ASCII, and the writer emits
    ``\\n`` without translation, so the encoded length is the on-disk size on
    every platform.
    """
    return json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True)


def _serialized_size(record: RunRecord) -> int:
    """The exact size in bytes of the JSON record as it is written to disk."""
    return len(_serialized_text(record.to_dict()).encode("utf-8"))


def _count_findings(record: RunRecord) -> int:
    return sum(len(analyzer.findings) for target in record.targets for analyzer in target.analyzers) + sum(
        len(analyzer.findings) for analyzer in record.project_analyzers
    )


def _drop_findings(record: RunRecord, dropped: int) -> RunRecord:
    """Drop *dropped* findings, target analyzers first and then project analyzers.

    Each analyzer loses findings from the end of its own tuple, so the first
    findings of the first analyzers survive longest.
    """
    remaining = dropped
    targets: list[RunTargetRecord] = []
    for target in record.targets:
        analyzers: list[RunAnalyzerRecord] = []
        for analyzer in target.analyzers:
            if remaining > 0 and analyzer.findings:
                cut = min(len(analyzer.findings), remaining)
                remaining -= cut
                analyzer = replace(analyzer, findings=analyzer.findings[: len(analyzer.findings) - cut])
            analyzers.append(analyzer)
        targets.append(replace(target, analyzers=tuple(analyzers)))

    project_analyzers: list[RunAnalyzerRecord] = []
    for analyzer in record.project_analyzers:
        if remaining > 0 and analyzer.findings:
            cut = min(len(analyzer.findings), remaining)
            remaining -= cut
            analyzer = replace(analyzer, findings=analyzer.findings[: len(analyzer.findings) - cut])
        project_analyzers.append(analyzer)

    return replace(record, targets=tuple(targets), project_analyzers=tuple(project_analyzers))


def _with_stored_findings(record: RunRecord, dropped: int, reported: int) -> RunRecord:
    """A record with *dropped* findings removed and a note naming the counts."""
    if dropped <= 0:
        return record
    note = (
        f"Findings truncated: stored {reported - dropped} of {reported} findings "
        f"to keep the run record under {RUN_RECORD_MAX_BYTES} bytes."
    )
    return replace(
        _drop_findings(record, dropped),
        truncated=True,
        truncation_note=_join_truncation_notes(record.truncation_note, [note]),
        reported_occurrence_count=reported,
    )


def _fewest_dropped_findings_that_fit(record: RunRecord, reported: int) -> int | None:
    """The smallest drop count that fits the cap, or ``None`` when even zero do not.

    Dropping more findings only shrinks the record, so a binary search over the
    drop count avoids re-serializing once per finding.
    """
    if _serialized_size(_with_stored_findings(record, reported, reported)) > RUN_RECORD_MAX_BYTES:
        return None
    low, high = 1, reported
    while low < high:
        middle = (low + high) // 2
        if _serialized_size(_with_stored_findings(record, middle, reported)) <= RUN_RECORD_MAX_BYTES:
            high = middle
        else:
            low = middle + 1
    return low


def _bound_run_record(record: RunRecord) -> tuple[RunRecord, str]:
    """Trim findings when needed and return the record with its serialized text.

    Module trees, session output, and timings are never written, so findings
    are the only content that can grow a record. Everything else that remains
    is display data, which makes findings the last thing to shorten. A
    shortened record always says so through ``truncated`` and
    ``truncation_note``; an oversized record is never stored silently. The
    serialized text produced for the size check is returned so the writer does
    not serialize the same record a second time.
    """
    text = _serialized_text(record.to_dict())
    if len(text.encode("utf-8")) <= RUN_RECORD_MAX_BYTES:
        return record, text

    reported_findings = _count_findings(record)
    bounded = record
    if reported_findings:
        dropped = _fewest_dropped_findings_that_fit(record, reported_findings)
        bounded = _with_stored_findings(
            record,
            reported_findings if dropped is None else dropped,
            reported_findings,
        )
        text = _serialized_text(bounded.to_dict())
        if len(text.encode("utf-8")) <= RUN_RECORD_MAX_BYTES:
            return bounded, text

    oversize_note = f"The stored record still exceeds {RUN_RECORD_MAX_BYTES} bytes after findings were truncated."
    bounded = replace(
        bounded,
        truncated=True,
        truncation_note=_join_truncation_notes(bounded.truncation_note, [oversize_note]),
    )
    return bounded, _serialized_text(bounded.to_dict())


def save_run(record: RunRecord, *, runs_dir: Path | None = None) -> RunRecord:
    """Persist a run record and return the stored record (with generated id)."""
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    resolved_runs_dir.mkdir(parents=True, exist_ok=True)

    stored_record = record
    if not _is_valid_run_id(stored_record.run_id) or _run_path(resolved_runs_dir, stored_record.run_id).exists():
        # A frozen or stepped clock can repeat an id, a caller may pass an id
        # that is already stored, and an id is a single path segment. Never
        # overwrite an existing run and never leave the runs directory.
        run_id = _generate_run_id()
        while _run_path(resolved_runs_dir, run_id).exists():
            run_id = _generate_run_id()
        stored_record = replace(record, run_id=run_id)

    # The write order is assigned from the stored history, not the clock. A
    # backwards clock step must not make a new run look older than the runs
    # already on disk.
    stored_record = replace(stored_record, sequence=_next_sequence(resolved_runs_dir))
    stored_record, serialized_text = _bound_run_record(stored_record)
    _atomic_write_text(_run_path(resolved_runs_dir, stored_record.run_id), serialized_text)

    _write_summary(resolved_runs_dir, RunSummary.from_record(stored_record))
    return stored_record


def prune_runs(runs_dir: Path | None, *, limit: int) -> int:
    """Delete the oldest readable run files beyond *limit*, returning the count removed.

    A negative limit disables pruning; zero keeps no runs. A record this build
    cannot load is left in place for ``runs prune`` to report, so a downgrade
    cannot silently delete newer history. Summary and acknowledgement sidecars
    whose run record is gone are collected too, so an upgrade leaves no
    unreachable state.
    """
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    removed = _prune_runs_beyond_limit(resolved_runs_dir, limit=limit)
    _remove_orphan_sidecars(resolved_runs_dir)
    return removed


def _prune_runs_beyond_limit(runs_dir: Path, *, limit: int) -> int:
    if limit < 0:
        return 0
    readable: list[tuple[tuple[int, int, str], Path]] = []
    for path in runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            readable.append((_run_order_key(sequence=record.sequence, run_id=run_id), path))
    if len(readable) <= limit:
        return 0
    readable.sort(key=lambda item: item[0], reverse=True)

    removed = 0
    for _order, path in reversed(readable[limit:]):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        try:
            path.unlink()
        except OSError:
            continue
        _remove_summary(runs_dir, run_id)
        _remove_acknowledgements(runs_dir, run_id)
        removed += 1
    return removed


def _remove_orphan_sidecars(runs_dir: Path, *, known_run_ids: set[str] | None = None) -> None:
    if not runs_dir.exists():
        return
    if known_run_ids is None:
        known_run_ids = {
            path.name[: -len(_RUN_JSON_SUFFIX)] for path in runs_dir.iterdir() if path.name.endswith(_RUN_JSON_SUFFIX)
        }
    for suffix in (_SUMMARY_SUFFIX, _ACKNOWLEDGED_SUFFIX):
        for sidecar_path in runs_dir.glob(f"*{suffix}"):
            run_id = sidecar_path.name[: -len(suffix)]
            if run_id in known_run_ids:
                continue
            _remove_file(sidecar_path)


def _remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _remove_run_files(runs_dir: Path, run_id: str) -> bool:
    removed = _remove_file(_run_path(runs_dir, run_id))
    _remove_summary(runs_dir, run_id)
    _remove_acknowledgements(runs_dir, run_id)
    return removed


@dataclass(frozen=True, slots=True)
class PruneReport:
    """What a store cleanup removed, split by reason."""

    removed: int = 0
    unreadable: int = 0
    over_limit: int = 0
    kept: int = 0
    #: Legacy records that were parsed and given a current summary sidecar.
    backfilled: int = 0
    removed_run_ids: tuple[str, ...] = ()
    #: Records this build cannot read but another schema version wrote. They are
    #: left for the build that wrote them unless the caller forces removal.
    protected: int = 0
    protected_run_ids: tuple[str, ...] = ()


def prune_unreadable_runs(
    *,
    runs_dir: Path | None = None,
    keep: int | None = None,
    project_path: str | None = None,
    all_projects: bool = False,
    force: bool = False,
    keep_run_id: str | None = None,
) -> PruneReport:
    """Remove run records this build cannot load, and optionally old readable ones.

    A current-schema summary sidecar is trusted as proof that the run saved
    successfully, so cleanup does not parse every record. A forced prune parses
    records anyway, which detects a record damaged after its sidecar was
    written. When a record has no usable sidecar, this pass parses it once and
    writes a current summary so later listings stay cheap. Backfilling is a
    sidecar cache upgrade, so it also covers readable records outside a scoped
    prune; the run records themselves are untouched. A forced prune parses
    without backfilling. A record from another
    schema version is left in place unless *force* is set, because it may be
    history a newer build still needs; deleting it is a permanent loss. A
    readable run is deleted only when the caller asks to keep a bounded number
    of the newest.
    That cut is scoped to *project_path* unless *all_projects* is set, so
    pruning one project's history never deletes another project's runs. Without
    a project scope and without *all_projects*, readable runs are left alone.

    A negative *keep* disables the cut; zero removes every readable run in the
    scope. A run named by *keep_run_id* is never deleted by that cut, so the
    record a caller has just written survives a clock step that would otherwise
    make it look like the oldest run.
    """
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None or not resolved_runs_dir.exists():
        return PruneReport()

    readable: list[tuple[tuple[int, int, str], str, str]] = []
    unreadable: list[str] = []
    protected: list[str] = []
    known_run_ids: set[str] = set()
    backfilled = 0
    for path in resolved_runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        known_run_ids.add(run_id)
        # A current-schema sidecar is written atomically beside a record that
        # saved successfully, so it is enough to prove the run is readable.
        # Parsing the record here made cleanup proportional to every stored
        # finding set. A forced prune still parses because it removes records
        # another schema wrote, and only the record proves that.
        summary = None if force else _read_summary_sidecar(resolved_runs_dir, run_id)
        if summary is not None:
            readable.append((_run_order_key(sequence=summary.sequence, run_id=run_id), run_id, summary.project_path))
            continue
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            readable.append((_run_order_key(sequence=record.sequence, run_id=run_id), run_id, record.project_path))
            # A sidecar from before project scoping is rejected by the reader,
            # so the record was parsed anyway. Store the current summary now:
            # otherwise every later listing pays the same parsing cost.
            if not force and _write_summary(resolved_runs_dir, RunSummary.from_record(record)):
                backfilled += 1
        elif isinstance(record, SkippedRun) and record.reason == "unknown_schema" and not force:
            protected.append(run_id)
        else:
            unreadable.append(run_id)

    readable.sort(key=lambda entry: entry[0], reverse=True)

    removed_ids: list[str] = []
    unreadable_removed = 0
    for run_id in unreadable:
        if _remove_run_files(resolved_runs_dir, run_id):
            removed_ids.append(run_id)
            unreadable_removed += 1

    scoped_readable = (
        readable
        if all_projects or project_path is None
        else [
            (_order, run_id, record_path)
            for _order, run_id, record_path in readable
            if _same_project_path(record_path, project_path)
        ]
    )
    over_limit_removed = 0
    if keep is not None and keep >= 0 and (all_projects or project_path is not None):
        for _order, run_id, _record_path in scoped_readable[keep:]:
            if keep_run_id is not None and run_id == keep_run_id:
                continue
            if _remove_run_files(resolved_runs_dir, run_id):
                removed_ids.append(run_id)
                over_limit_removed += 1

    _remove_orphan_sidecars(resolved_runs_dir, known_run_ids=known_run_ids)
    return PruneReport(
        removed=len(removed_ids),
        unreadable=unreadable_removed,
        over_limit=over_limit_removed,
        kept=len(scoped_readable) - over_limit_removed,
        backfilled=backfilled,
        removed_run_ids=tuple(removed_ids),
        protected=len(protected),
        protected_run_ids=tuple(protected),
    )


@dataclass(frozen=True, slots=True)
class RunHistoryPolicy:
    """Whether analyses are stored and how many are retained."""

    enabled: bool = True
    limit: int = DEFAULT_RUN_HISTORY_LIMIT


def run_history_policy(raw: Mapping[str, object]) -> RunHistoryPolicy:
    """Read the retention policy from a merged configuration mapping."""
    section = raw.get("run_history")
    if not as_mapping(section):
        return RunHistoryPolicy()
    limit_value = section.get("limit", DEFAULT_RUN_HISTORY_LIMIT)
    limit = limit_value if as_int(limit_value) and limit_value > 0 else DEFAULT_RUN_HISTORY_LIMIT
    return RunHistoryPolicy(enabled=bool(section.get("enabled", True)), limit=limit)


def _apply_history_limit(runs_dir: Path, *, limit: int, project_path: str, keep_run_id: str | None = None) -> None:
    """Apply the history limit to one project's readable runs.

    Unreadable records are cleaned globally, and a record from another schema
    version is left for its own build. Only the readable records that belong to
    *project_path* are cut, so saving in one project never deletes another
    project's history. The record this caller just wrote is never part of the
    cut.
    """
    prune_unreadable_runs(runs_dir=runs_dir, keep=limit, project_path=project_path, keep_run_id=keep_run_id)


def save_run_for_history(
    record: RunRecord,
    *,
    policy: RunHistoryPolicy,
    runs_dir: Path | None = None,
) -> RunRecord | None:
    """Save a run when history is enabled, then apply the retention limit."""
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None:
        return None
    if not policy.enabled:
        # Recording is off, but retention still applies to this project's
        # records already on disk.
        _apply_history_limit(resolved_runs_dir, limit=policy.limit, project_path=record.project_path)
        return None
    try:
        stored = save_run(record, runs_dir=resolved_runs_dir)
    except OSError:
        return None
    _apply_history_limit(
        resolved_runs_dir, limit=policy.limit, project_path=stored.project_path, keep_run_id=stored.run_id
    )
    return stored


def list_runs(*, runs_dir: Path | None = None, project_path: str | None = None) -> tuple[RunSummary, ...]:
    """List persisted runs newest-first, optionally scoped to one project.

    Summaries are read from small per-run sidecar files so a run with a large
    finding set is not fully parsed just to populate the run list. A run
    written before the sidecar existed is summarized in memory; listing never
    writes to the run store. When *project_path* is given, records whose
    sidecar names another project are skipped without parsing, and only
    sidecar-less records are parsed to decide whether they belong.
    """
    return scan_runs(runs_dir=runs_dir, project_path=project_path).summaries


def scan_runs(
    *,
    runs_dir: Path | None = None,
    verify: bool = False,
    project_path: str | None = None,
) -> RunScan:
    """List readable runs and the run files this build cannot load.

    A current-schema summary sidecar is written atomically beside a record
    that saved successfully, so a valid sidecar is the listing source; parsing
    every multi-megabyte record just to list its run made the store's read cost
    proportional to all stored finding text. A record with no sidecar, or one
    written by another build, is parsed and classified as before. With
    *verify*, every record is parsed so a damaged record is reported even when a
    valid sidecar still describes it. Skipped files stay on disk until
    ``prune_unreadable_runs`` removes them, so a user can inspect them first.

    *project_path* scopes the listing to one project. A sidecar for another
    project is skipped without parsing its record; only sidecar-less records
    are parsed, and their stored project path decides whether they belong.
    """
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None or not resolved_runs_dir.exists():
        return RunScan()

    project_key = _project_path_key(project_path) if project_path else None
    summary_entries: list[tuple[tuple[int, int, str], RunSummary]] = []
    skipped_entries: list[tuple[tuple[int, int, str], SkippedRun]] = []
    for path in resolved_runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        sidecar = _read_summary_sidecar(resolved_runs_dir, run_id)
        summary = None if verify else sidecar
        if summary is not None:
            if project_key is not None and _project_path_key(summary.project_path) != project_key:
                continue
            summary_entries.append((_run_order_key(sequence=summary.sequence, run_id=run_id), summary))
            continue
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            if project_key is not None and _project_path_key(record.project_path) != project_key:
                continue
            summary_entries.append(
                (_run_order_key(sequence=record.sequence, run_id=run_id), RunSummary.from_record(record))
            )
            continue
        # A verified listing ignores the sidecar for readability, but it can
        # still place a damaged record in a project scope.
        if verify and (record is None or not record.project_path) and sidecar is not None:
            record = (
                SkippedRun(run_id, "unreadable", "the run record could not be read")
                if record is None
                else replace(record, project_path=sidecar.project_path)
            )
        skipped_entry = (
            record if record is not None else SkippedRun(run_id, "unreadable", "the run record could not be read")
        )
        if project_key is not None:
            skipped_path = skipped_entry.project_path
            # An unattributable record could belong to this project, so it is
            # reported; one that names another project is not this scope.
            if skipped_path and _project_path_key(skipped_path) != project_key:
                continue
        # A damaged record with a readable sidecar still carries the sequence
        # that placed it; one without a sidecar falls back to its run id.
        skipped_sequence = 0 if sidecar is None else sidecar.sequence
        skipped_entries.append((_run_order_key(sequence=skipped_sequence, run_id=run_id), skipped_entry))
    summary_entries.sort(key=lambda entry: entry[0], reverse=True)
    skipped_entries.sort(key=lambda entry: entry[0], reverse=True)
    return RunScan(
        summaries=tuple(summary for _order, summary in summary_entries),
        skipped=tuple(skipped for _order, skipped in skipped_entries),
    )


def load_run(run_id: str, *, runs_dir: Path | None = None) -> RunRecord | None:
    if not _is_valid_run_id(run_id):
        return None
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None:
        return None
    record = _read_run_file(_run_path(resolved_runs_dir, run_id), run_id)
    return record if isinstance(record, RunRecord) else None


def delete_run(run_id: str, *, runs_dir: Path | None = None) -> bool:
    """Delete a persisted run by id, returning True when a file was removed."""
    if not _is_valid_run_id(run_id):
        return False
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None:
        return False
    path = _run_path(resolved_runs_dir, run_id)
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    _remove_summary(resolved_runs_dir, run_id)
    _remove_acknowledgements(resolved_runs_dir, run_id)
    return True


def _lenient_text(payload: Mapping[str, JsonValue], key: str) -> str:
    """A text field from a record this build may not be able to parse."""
    value = payload.get(key)
    return value if as_str(value) else ""


def _read_summary_sidecar(runs_dir: Path, run_id: str) -> RunSummary | None:
    """Read a summary sidecar, ignoring one written by another build.

    A sidecar from another schema version is ignored, so the caller falls back
    to the run record. A sidecar written before the version and collapsed-count
    fields existed is still a summary of this project's run: it is accepted when
    it carries the identity, project path, and count fields, and its raw count
    stands in for the collapsed count. The project path is required because a
    versionless sidecar may predate project scoping, and accepting one without a
    path would hide a scoped run that the record can attribute. Re-parsing every
    multi-megabyte record to recover the exact collapsed count made listing
    proportional to all stored finding text.
    """
    path = _summary_path(runs_dir, run_id)
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not as_json_object(payload):
        return None
    stored_run_id = payload.get("run_id")
    if stored_run_id is not None and stored_run_id != run_id:
        return None
    version = payload.get("schema_version")
    if version is not None and version != RUN_RECORD_SCHEMA_VERSION:
        return None
    if not {"run_id", "started_at", "project_path"} <= payload.keys():
        return None
    if "occurrences" not in payload and "issue_count" not in payload:
        return None
    try:
        return RunSummary.from_dict(payload)
    except ValueError:
        return None


def _atomic_write_text(path: Path, text: str) -> None:
    """Write serialized JSON text atomically to an owner-only temp file."""
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        # A fixed newline keeps the written size equal to the bytes the record
        # cap measures, including on Windows where text mode would otherwise
        # translate every newline to CRLF and grow the file past the cap.
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def _atomic_write_json(path: Path, payload: object) -> None:
    """Write JSON through a unique temp file and an atomic replace.

    A crash mid-write then leaves the previous record (or no record) instead of
    a truncated one that no pruner can recognise. Run history holds source
    paths and finding text, so the record is owner-only.
    """
    _atomic_write_text(path, _serialized_text(payload))


def _write_summary(runs_dir: Path, summary: RunSummary) -> bool:
    payload: JsonObject = {"schema_version": RUN_RECORD_SCHEMA_VERSION, **summary.to_dict()}
    try:
        _atomic_write_json(_summary_path(runs_dir, summary.run_id), payload)
    except (OSError, TypeError, ValueError):
        return False
    return True


def _remove_summary(runs_dir: Path, run_id: str) -> None:
    try:
        _summary_path(runs_dir, run_id).unlink()
    except OSError:
        return


def load_run_acknowledgements(run_id: str, *, runs_dir: Path | None = None) -> frozenset[str]:
    """The finding keys acknowledged for a stored run.

    A missing or unreadable sidecar means the run has no acknowledgements; it
    never blocks opening the run.
    """
    if not _is_valid_run_id(run_id):
        return frozenset()
    resolved_runs_dir = get_runs_dir_or_none() if runs_dir is None else runs_dir
    if resolved_runs_dir is None:
        return frozenset()
    return _load_acknowledged_file(_acknowledged_path(resolved_runs_dir, run_id))


def save_run_acknowledgements(
    run_id: str,
    keys: frozenset[str] | set[str],
    *,
    runs_dir: Path | None = None,
) -> bool:
    """Persist the acknowledged finding keys for a stored run.

    Returns ``False`` when the run id is invalid or the cache cannot be
    written; acknowledgement then stays a session-only convenience.
    """
    if not _is_valid_run_id(run_id):
        return False
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    path = _acknowledged_path(resolved_runs_dir, run_id)
    if not keys:
        return _remove_file(path) or not path.exists()
    try:
        resolved_runs_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(path, sorted(keys))
    except (OSError, TypeError, ValueError):
        return False
    return True


def _load_acknowledged_file(path: Path) -> frozenset[str]:
    if not path.exists():
        return frozenset()
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return frozenset()
    if not as_json_array(payload):
        return frozenset()
    return frozenset(item for item in payload if as_str(item))


def _remove_acknowledgements(runs_dir: Path, run_id: str) -> None:
    _remove_file(_acknowledged_path(runs_dir, run_id))


def _read_run_file(path: Path, run_id: str) -> RunRecord | SkippedRun | None:
    """Read one run record, classifying why it cannot be loaded when it cannot."""
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return SkippedRun(run_id, "unreadable", "the file is not valid JSON")
    if not as_json_object(payload):
        return SkippedRun(run_id, "unreadable", "the file is not a JSON object")
    stored_run_id = payload.get("run_id")
    if stored_run_id is not None and stored_run_id != run_id:
        return SkippedRun(run_id, "unreadable", "the run id does not match the file name")
    version = payload.get("schema_version")
    if version not in _READABLE_SCHEMA_VERSIONS:
        return SkippedRun(
            run_id=run_id,
            reason="unknown_schema",
            detail=(
                f"the record declares schema version {version!r}; this build reads version {RUN_RECORD_SCHEMA_VERSION}"
            ),
            project_path=_lenient_text(payload, "project_path"),
        )
    missing = _missing_required_run_fields(payload)
    if missing:
        return SkippedRun(run_id, "unreadable", missing, project_path=_lenient_text(payload, "project_path"))
    try:
        if version == 1:
            return RunRecord.from_v1(payload)
        return RunRecord.from_dict(payload)
    except ValueError as exc:
        return SkippedRun(run_id, "unreadable", str(exc))


def _nested_bucket_problems(payload: Mapping[str, JsonValue], *, path: str, depth: int = 0) -> list[str]:
    """Describe a nested object bucket whose elements or shape were lost."""
    if depth > _MAX_BUCKET_DEPTH:
        return [f"field {path!r} is nested too deeply"]
    problems: list[str] = []
    for key in _NESTED_OBJECT_LIST_FIELDS:
        if key not in payload:
            continue
        label = f"{path}{key}"
        value = payload.get(key)
        if not as_json_array(value):
            problems.append(f"field {label!r} must be a list")
            continue
        for index, item in enumerate(value):
            if not as_json_object(item):
                problems.append(f"field {label!r} must contain only objects")
                break
            problems.extend(_nested_bucket_problems(item, path=f"{label}[{index}].", depth=depth + 1))
    for key in _RUN_MAPPING_FIELDS:
        value = payload.get(key)
        if as_json_object(value):
            problems.extend(_nested_bucket_problems(value, path=f"{path}{key}.", depth=depth + 1))
    return problems


def _missing_required_run_fields(payload: Mapping[str, JsonValue]) -> str:
    """Describe the required fields a stored record does not carry.

    A record with no ``run_id``, ``started_at``, ``finished_at``, or
    ``targets`` is a truncated or manually written file, not a run with no
    findings. Reading it as a completed empty run would let prune keep it and
    ``latest`` serve it. ``project_tag`` may legitimately be empty, so it must
    be present as text rather than non-empty. A bucket that is present must
    hold objects: an array whose elements were lost decodes to an empty bucket
    and would otherwise pass as a run with no findings.
    """
    problems: list[str] = []
    for key in _REQUIRED_RUN_TEXT_FIELDS:
        value = payload.get(key)
        if key not in payload:
            problems.append(f"required field {key!r} is missing")
        elif not as_str(value) or not value.strip():
            problems.append(f"required field {key!r} must be a non-empty string")
    project_tag = payload.get("project_tag")
    if "project_tag" not in payload:
        problems.append("required field 'project_tag' is missing")
    elif not as_str(project_tag):
        problems.append("required field 'project_tag' must be a string")
    if "targets" not in payload:
        problems.append("required field 'targets' is missing")
    for key in _RUN_OBJECT_LIST_FIELDS:
        if key not in payload:
            continue
        value = payload.get(key)
        label = "required field" if key == "targets" else "field"
        if not as_json_array(value):
            problems.append(f"{label} {key!r} must be a list")
        elif not all(as_json_object(item) for item in value):
            problems.append(f"{label} {key!r} must contain only objects")
        else:
            for index, item in enumerate(value):
                if as_json_object(item):  # pragma: no branch - the preceding check guarantees mappings
                    problems.extend(_nested_bucket_problems(item, path=f"{key}[{index}]."))
    return "; ".join(problems)


__all__ = [
    "DEFAULT_RUN_HISTORY_LIMIT",
    "RUN_RECORD_MAX_BYTES",
    "PruneReport",
    "RunHistoryPolicy",
    "delete_run",
    "get_runs_dir",
    "get_runs_dir_or_none",
    "list_runs",
    "load_run",
    "load_run_acknowledgements",
    "prune_runs",
    "prune_unreadable_runs",
    "run_history_policy",
    "runs_dir_location",
    "save_run",
    "save_run_acknowledgements",
    "save_run_for_history",
    "scan_runs",
]
