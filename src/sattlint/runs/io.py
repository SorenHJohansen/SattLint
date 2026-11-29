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
from typing import cast
from uuid import uuid4

from .. import cache as cache_module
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
_REQUIRED_RUN_TEXT_FIELDS = ("run_id", "started_at")

RUN_RECORD_MAX_BYTES = 8 * 1024 * 1024
RUN_OUTPUT_LINE_LIMIT = 2000
RUN_OUTPUT_CHAR_LIMIT = 512 * 1024
RUN_ANALYZER_SUMMARY_CHAR_LIMIT = 4000

_TRUNCATION_MARKER = " [truncated]"
_RUN_JSON_SUFFIX = ".json"
_SUMMARY_SUFFIX = ".summary"
#: Sidecars written by the removed per-run acknowledgement feature. Only the
#: cleanup paths know this name now, so an upgraded cache does not keep them.
_LEGACY_ACKNOWLEDGED_SUFFIX = ".acknowledged"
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


def _generate_run_id() -> str:
    """A sortable run id that stays unique when the clock repeats.

    The microsecond timestamp alone collides on a stepped or frozen clock, so a
    short random suffix keeps two runs in the same microsecond apart.
    """
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:6]}"


def _truncate_text(text: str, limit: int) -> str:
    """Cut *text* to *limit* characters, keeping a visible truncation marker."""
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    if limit <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:limit]
    return f"{text[: limit - len(_TRUNCATION_MARKER)]}{_TRUNCATION_MARKER}"


def _bound_output_lines(lines: tuple[str, ...]) -> tuple[tuple[str, ...], list[str]]:
    notes: list[str] = []
    if len(lines) > RUN_OUTPUT_LINE_LIMIT:
        notes.append(f"Session output truncated: kept the first {RUN_OUTPUT_LINE_LIMIT} of {len(lines)} lines.")

    kept: list[str] = []
    used_characters = 0
    reached_character_limit = False
    for line in lines[:RUN_OUTPUT_LINE_LIMIT]:
        remaining = RUN_OUTPUT_CHAR_LIMIT - used_characters
        if remaining <= 0:
            reached_character_limit = True
            break
        if len(line) > remaining:
            kept.append(line[:remaining])
            reached_character_limit = True
            break
        kept.append(line)
        used_characters += len(line)

    if reached_character_limit:
        notes.append(f"Session output truncated at the {RUN_OUTPUT_CHAR_LIMIT} character limit.")
    return tuple(kept), notes


def _bound_analyzers(
    analyzers: tuple[RunAnalyzerRecord, ...],
    notes: list[str],
) -> tuple[RunAnalyzerRecord, ...]:
    bounded: list[RunAnalyzerRecord] = []
    truncated_any = False
    for analyzer in analyzers:
        summary = analyzer.summary
        if summary is not None and len(summary) > RUN_ANALYZER_SUMMARY_CHAR_LIMIT:
            analyzer = replace(analyzer, summary=_truncate_text(summary, RUN_ANALYZER_SUMMARY_CHAR_LIMIT))
            truncated_any = True
        bounded.append(analyzer)
    if truncated_any:
        note = f"Analyzer summaries truncated to {RUN_ANALYZER_SUMMARY_CHAR_LIMIT} characters."
        if note not in notes:
            notes.append(note)
    return tuple(bounded)


def _join_truncation_notes(existing: str | None, notes: list[str]) -> str | None:
    parts = [existing] if existing else []
    parts.extend(notes)
    return "; ".join(parts) if parts else None


def _serialized_size(record: RunRecord) -> int:
    """The exact size of the JSON record as it is written to disk."""
    return len(json.dumps(record.to_dict(), ensure_ascii=True, indent=2, sort_keys=True))


def _count_findings(record: RunRecord) -> int:
    return sum(len(analyzer.findings) for target in record.targets for analyzer in target.analyzers) + sum(
        len(analyzer.findings) for analyzer in record.project_analyzers
    )


def _drop_findings(record: RunRecord, dropped: int) -> RunRecord:
    """Drop *dropped* findings, target analyzers first and then project analyzers.

    Each analyzer loses findings from the end of its own tuple, so the first
    findings of the first analyzers survive longest. The analyzer's
    ``issue_count`` is left untouched: it records how many the analyzer
    reported, not how many fit in the stored record.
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


def _bound_run_record(record: RunRecord) -> RunRecord:
    """Bound session output, analyzer summaries, findings, and module trees.

    A shortened record always says so through ``truncated`` and
    ``truncation_note``; an oversized record is never stored silently.
    """
    notes: list[str] = []
    output_lines, output_notes = _bound_output_lines(record.output_lines)
    notes.extend(output_notes)
    targets = tuple(replace(target, analyzers=_bound_analyzers(target.analyzers, notes)) for target in record.targets)
    project_analyzers = _bound_analyzers(record.project_analyzers, notes)

    bounded = replace(
        record,
        targets=targets,
        project_analyzers=project_analyzers,
        output_lines=output_lines,
        truncated=record.truncated or bool(notes),
        truncation_note=_join_truncation_notes(record.truncation_note, notes),
    )
    if _serialized_size(bounded) <= RUN_RECORD_MAX_BYTES:
        return bounded

    if bounded.output_lines:
        drop_output_note = (
            f"Session output truncated to empty because the run record exceeded {RUN_RECORD_MAX_BYTES} bytes."
        )
        bounded = replace(
            bounded,
            output_lines=(),
            truncated=True,
            truncation_note=_join_truncation_notes(bounded.truncation_note, [drop_output_note]),
        )
        if _serialized_size(bounded) <= RUN_RECORD_MAX_BYTES:
            return bounded

    reported_findings = _count_findings(bounded)
    if reported_findings:
        dropped = _fewest_dropped_findings_that_fit(bounded, reported_findings)
        bounded = _with_stored_findings(bounded, reported_findings if dropped is None else dropped, reported_findings)
        if _serialized_size(bounded) <= RUN_RECORD_MAX_BYTES:
            return bounded

    if any(target.module is not None for target in bounded.targets):
        drop_modules_note = f"Module trees dropped because the run record exceeded {RUN_RECORD_MAX_BYTES} bytes."
        bounded = replace(
            bounded,
            targets=tuple(replace(target, module=None) for target in bounded.targets),
            truncated=True,
            truncation_note=_join_truncation_notes(bounded.truncation_note, [drop_modules_note]),
        )
        if _serialized_size(bounded) <= RUN_RECORD_MAX_BYTES:
            return bounded

    oversize_note = (
        f"The run record still exceeds {RUN_RECORD_MAX_BYTES} bytes after session output, stored findings, "
        "and module trees were truncated."
    )
    return replace(
        bounded,
        truncated=True,
        truncation_note=_join_truncation_notes(bounded.truncation_note, [oversize_note]),
    )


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

    stored_record = _bound_run_record(stored_record)
    payload = stored_record.to_dict()
    _atomic_write_json(_run_path(resolved_runs_dir, stored_record.run_id), payload)

    _write_summary(resolved_runs_dir, RunSummary.from_record(stored_record))
    return stored_record


def prune_runs(runs_dir: Path | None, *, limit: int) -> int:
    """Delete the oldest readable run files beyond *limit*, returning the count removed.

    A negative limit disables pruning; zero keeps no runs. A record this build
    cannot load is left in place for ``runs prune`` to report, so a downgrade
    cannot silently delete newer history. Summary sidecars whose run record is
    gone are collected too, and legacy acknowledgement sidecars from the removed
    per-run feature are deleted, so an upgrade leaves no unreachable state.
    """
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    removed = _prune_runs_beyond_limit(resolved_runs_dir, limit=limit)
    _remove_orphan_sidecars(resolved_runs_dir)
    return removed


def _prune_runs_beyond_limit(runs_dir: Path, *, limit: int) -> int:
    if limit < 0:
        return 0
    paths = sorted(runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"), key=lambda path: path.name, reverse=True)
    readable = [
        path for path in paths if isinstance(_read_run_file(path, path.name[: -len(_RUN_JSON_SUFFIX)]), RunRecord)
    ]
    if len(readable) <= limit:
        return 0

    removed = 0
    for path in reversed(readable[limit:]):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        try:
            path.unlink()
        except OSError:
            continue
        _remove_summary(runs_dir, run_id)
        _remove_legacy_acknowledgements(runs_dir, run_id)
        removed += 1
    return removed


def _remove_orphan_sidecars(runs_dir: Path) -> None:
    if not runs_dir.exists():
        return
    for sidecar_path in runs_dir.glob(f"*{_SUMMARY_SUFFIX}"):
        run_id = sidecar_path.name[: -len(_SUMMARY_SUFFIX)]
        if _run_path(runs_dir, run_id).exists():
            continue
        _remove_file(sidecar_path)
    # No live format writes this sidecar, so every remaining file is stale.
    for legacy_path in runs_dir.glob(f"*{_LEGACY_ACKNOWLEDGED_SUFFIX}"):
        _remove_file(legacy_path)


def _remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _remove_run_files(runs_dir: Path, run_id: str) -> bool:
    removed = _remove_file(_run_path(runs_dir, run_id))
    _remove_summary(runs_dir, run_id)
    _remove_legacy_acknowledgements(runs_dir, run_id)
    return removed


@dataclass(frozen=True, slots=True)
class PruneReport:
    """What a store cleanup removed, split by reason."""

    removed: int = 0
    unreadable: int = 0
    over_limit: int = 0
    kept: int = 0
    removed_run_ids: tuple[str, ...] = ()
    #: Records this build cannot read but another schema version wrote. They are
    #: left for the build that wrote them unless the caller forces removal.
    protected: int = 0
    protected_run_ids: tuple[str, ...] = ()


def _same_project_path(left: str, right: str) -> bool:
    return os.path.normcase(left) == os.path.normcase(right)


def prune_unreadable_runs(
    *,
    runs_dir: Path | None = None,
    keep: int | None = None,
    project_path: str | None = None,
    all_projects: bool = False,
    force: bool = False,
) -> PruneReport:
    """Remove run records this build cannot load, and optionally old readable ones.

    Corrupt records are always removed: no project can claim them, and a record
    a newer build wrote must not block cleanup. A record from another schema
    version is left in place unless *force* is set, because it may be history a
    newer build still needs; deleting it is a permanent loss. A readable run is
    deleted only when the caller asks to keep a bounded number of the newest.
    That cut is scoped to *project_path* unless *all_projects* is set, so
    pruning one project's history never deletes another project's runs. Without
    a project scope and without *all_projects*, readable runs are left alone.

    A negative *keep* disables the cut; zero removes every readable run in the
    scope.
    """
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    if not resolved_runs_dir.exists():
        return PruneReport()

    paths = sorted(resolved_runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"), key=lambda path: path.name, reverse=True)
    readable: list[tuple[str, str]] = []
    unreadable: list[str] = []
    protected: list[str] = []
    for path in paths:
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            readable.append((run_id, record.project_path))
        elif isinstance(record, SkippedRun) and record.reason == "unknown_schema" and not force:
            protected.append(run_id)
        else:
            unreadable.append(run_id)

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
            (run_id, record_path) for run_id, record_path in readable if _same_project_path(record_path, project_path)
        ]
    )
    over_limit_removed = 0
    if keep is not None and keep >= 0 and (all_projects or project_path is not None):
        for run_id, _record_path in scoped_readable[keep:]:
            if _remove_run_files(resolved_runs_dir, run_id):
                removed_ids.append(run_id)
                over_limit_removed += 1

    _remove_orphan_sidecars(resolved_runs_dir)
    return PruneReport(
        removed=len(removed_ids),
        unreadable=unreadable_removed,
        over_limit=over_limit_removed,
        kept=len(scoped_readable) - over_limit_removed,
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
    if not isinstance(section, Mapping):
        return RunHistoryPolicy()
    mapping = cast(Mapping[str, object], section)
    limit_value = mapping.get("limit", DEFAULT_RUN_HISTORY_LIMIT)
    limit = (
        limit_value
        if isinstance(limit_value, int) and not isinstance(limit_value, bool) and limit_value > 0
        else DEFAULT_RUN_HISTORY_LIMIT
    )
    return RunHistoryPolicy(enabled=bool(mapping.get("enabled", True)), limit=limit)


def _apply_history_limit(runs_dir: Path, *, limit: int, project_path: str) -> None:
    """Apply the history limit to one project's readable runs.

    Unreadable records are cleaned globally, and a record from another schema
    version is left for its own build. Only the readable records that belong to
    *project_path* are cut, so saving in one project never deletes another
    project's history.
    """
    prune_unreadable_runs(runs_dir=runs_dir, keep=limit, project_path=project_path)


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
    _apply_history_limit(resolved_runs_dir, limit=policy.limit, project_path=stored.project_path)
    return stored


def list_runs(*, runs_dir: Path | None = None) -> tuple[RunSummary, ...]:
    """List persisted runs newest-first.

    Summaries are read from small per-run sidecar files so a run with a large
    finding set is not fully parsed just to populate the run list. A run
    written before the sidecar existed is summarized in memory; listing never
    writes to the run store.
    """
    return scan_runs(runs_dir=runs_dir).summaries


def scan_runs(*, runs_dir: Path | None = None) -> RunScan:
    """List readable runs and the run files this build cannot load.

    A run file is skipped when its record cannot be read or belongs to another
    schema version. A summary sidecar written by another build is ignored, so
    listing and pruning agree on what "unreadable" means. Skipped files stay on
    disk until ``prune_unreadable_runs`` removes them, so a user can inspect
    them first.
    """
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    if not resolved_runs_dir.exists():
        return RunScan()

    summaries: list[RunSummary] = []
    skipped: list[SkippedRun] = []
    for path in sorted(resolved_runs_dir.glob(f"*{_RUN_JSON_SUFFIX}"), key=lambda p: p.name, reverse=True):
        run_id = path.name[: -len(_RUN_JSON_SUFFIX)]
        # The record decides readability. A sidecar is only a cached summary of
        # a record this build can load, so it can never hide a corrupt or
        # foreign record from listing or pruning.
        record = _read_run_file(path, run_id)
        if isinstance(record, RunRecord):
            summary = _read_summary_sidecar(resolved_runs_dir, run_id)
            summaries.append(summary if summary is not None else RunSummary.from_record(record))
        elif record is None:
            skipped.append(SkippedRun(run_id, "unreadable", "the run record could not be read"))
        else:
            skipped.append(record)
    return RunScan(summaries=tuple(summaries), skipped=tuple(skipped))


def load_run(run_id: str, *, runs_dir: Path | None = None) -> RunRecord | None:
    if not _is_valid_run_id(run_id):
        return None
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    record = _read_run_file(_run_path(resolved_runs_dir, run_id), run_id)
    return record if isinstance(record, RunRecord) else None


def delete_run(run_id: str, *, runs_dir: Path | None = None) -> bool:
    """Delete a persisted run by id, returning True when a file was removed."""
    if not _is_valid_run_id(run_id):
        return False
    resolved_runs_dir = get_runs_dir() if runs_dir is None else runs_dir
    path = _run_path(resolved_runs_dir, run_id)
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    _remove_summary(resolved_runs_dir, run_id)
    _remove_legacy_acknowledgements(resolved_runs_dir, run_id)
    return True


def _lenient_text(payload: Mapping[str, object], key: str) -> str:
    """A text field from a record this build may not be able to parse."""
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _read_summary_sidecar(runs_dir: Path, run_id: str) -> RunSummary | None:
    """Read a summary sidecar, ignoring one written by another build.

    The sidecar must declare exactly this build's schema version; a missing or
    different version means another build wrote it, so it returns nothing and
    the caller falls back to the run record. The record then decides whether the
    run is readable at all, which keeps listing and pruning in agreement and
    prevents a foreign sidecar from hiding a skipped record.
    """
    path = _summary_path(runs_dir, run_id)
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    payload_map = cast(dict[str, object], payload)
    if payload_map.get("schema_version") != RUN_RECORD_SCHEMA_VERSION:
        return None
    if "finding_count" not in payload_map or "occurrences" not in payload_map:
        # A sidecar written before the two counts existed cannot state both, and
        # reporting its raw count as the finding count is the mismatch this
        # avoids. The record beside it carries the truth, so summarize from it.
        return None
    try:
        return RunSummary.from_dict(payload_map)
    except ValueError:
        return None


def _atomic_write_json(path: Path, payload: object) -> None:
    """Write JSON through a unique temp file and an atomic replace.

    A crash mid-write then leaves the previous record (or no record) instead of
    a truncated one that no pruner can recognise. Run history holds source
    paths and finding text, so the record is owner-only.
    """
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def _write_summary(runs_dir: Path, summary: RunSummary) -> None:
    payload: dict[str, object] = {"schema_version": RUN_RECORD_SCHEMA_VERSION, **summary.to_dict()}
    try:
        _atomic_write_json(_summary_path(runs_dir, summary.run_id), payload)
    except (OSError, TypeError, ValueError):
        return


def _remove_summary(runs_dir: Path, run_id: str) -> None:
    try:
        _summary_path(runs_dir, run_id).unlink()
    except OSError:
        return


def _remove_legacy_acknowledgements(runs_dir: Path, run_id: str) -> None:
    _remove_file(runs_dir / f"{run_id}{_LEGACY_ACKNOWLEDGED_SUFFIX}")


def _read_run_file(path: Path, run_id: str) -> RunRecord | SkippedRun | None:
    """Read one run record, classifying why it cannot be loaded when it cannot."""
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return SkippedRun(run_id, "unreadable", "the file is not valid JSON")
    if not isinstance(payload, dict):
        return SkippedRun(run_id, "unreadable", "the file is not a JSON object")
    payload_map = cast(dict[str, object], payload)
    version = payload_map.get("schema_version")
    if version not in _READABLE_SCHEMA_VERSIONS:
        return SkippedRun(
            run_id=run_id,
            reason="unknown_schema",
            detail=(
                f"the record declares schema version {version!r}; this build reads version {RUN_RECORD_SCHEMA_VERSION}"
            ),
            project_path=_lenient_text(payload_map, "project_path"),
        )
    missing = _missing_required_run_fields(payload_map)
    if missing:
        return SkippedRun(run_id, "unreadable", missing, project_path=_lenient_text(payload_map, "project_path"))
    try:
        if version == 1:
            return RunRecord.from_v1(payload_map)
        return RunRecord.from_dict(payload_map)
    except ValueError as exc:
        return SkippedRun(run_id, "unreadable", str(exc))


def _missing_required_run_fields(payload: Mapping[str, object]) -> str:
    """Describe the required fields a stored record does not carry.

    A record with no ``run_id``, ``started_at``, or ``targets`` is a truncated
    or manually written file, not a run with no findings. Reading it as a
    completed empty run would let prune keep it and ``latest`` serve it.
    """
    problems: list[str] = []
    for key in _REQUIRED_RUN_TEXT_FIELDS:
        value = payload.get(key)
        if key not in payload:
            problems.append(f"required field {key!r} is missing")
        elif not isinstance(value, str) or not value.strip():
            problems.append(f"required field {key!r} must be a non-empty string")
    if "targets" not in payload:
        problems.append("required field 'targets' is missing")
    elif not isinstance(payload.get("targets"), (list, tuple)):
        problems.append("required field 'targets' must be a list")
    return "; ".join(problems)


__all__ = [
    "DEFAULT_RUN_HISTORY_LIMIT",
    "RUN_ANALYZER_SUMMARY_CHAR_LIMIT",
    "RUN_OUTPUT_CHAR_LIMIT",
    "RUN_OUTPUT_LINE_LIMIT",
    "RUN_RECORD_MAX_BYTES",
    "PruneReport",
    "RunHistoryPolicy",
    "delete_run",
    "get_runs_dir",
    "get_runs_dir_or_none",
    "list_runs",
    "load_run",
    "prune_runs",
    "prune_unreadable_runs",
    "run_history_policy",
    "runs_dir_location",
    "save_run",
    "save_run_for_history",
    "scan_runs",
]
