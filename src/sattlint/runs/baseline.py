"""Checked-in baseline of accepted findings.

A baseline records the findings a team has decided are known, so a later run
can fail only on new or more severe ones. The document lives next to the
project file and is meant to be committed. It stores identities and a small
human-readable match record, never absolute paths or source snippets.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal, TypedDict
from uuid import uuid4

from ..cache.decoding import as_int, as_json_array, as_json_object, as_str, known_value
from ..models.severity import SEVERITIES, Severity
from ..types import JsonObject, JsonValue

BASELINE_SCHEMA_VERSION = 1
BASELINE_FILENAME = ".sattlint-baseline.json"

type BaselineStatus = Literal["unchanged", "moved", "changed", "added", "stale"]

type BaselineFailOn = Literal["error", "warning", "any", "none"]

_SEVERITY_RANK: dict[Severity, int] = {"info": 0, "warning": 1, "error": 2}

#: The severities a document may name. The membership check narrows the stored
#: text to the ``Severity`` alias, so a reader never casts the value it proved.
_SEVERITY_VALUES: tuple[Severity, ...] = tuple(SEVERITIES)


class BaselineError(Exception):
    """A baseline file could not be read, parsed, or written."""


class BaselineNotFoundError(BaselineError):
    """The requested baseline file does not exist."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"Baseline file {path} was not found.")


class BaselineInvalidError(BaselineError):
    """The baseline path is unusable or the document does not match the schema."""


class BaselineWriteError(BaselineError):
    """The baseline document could not be written."""


def utc_now_iso() -> str:
    """The UTC ``...Z`` timestamp form used by the run store."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _is_absolute_path_text(value: str) -> bool:
    return PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()


def _required_text(payload: Mapping[str, JsonValue], key: str) -> str:
    value = payload.get(key)
    if not as_str(value):
        raise ValueError(f"{key!r} must be a string")
    return value


def _non_empty_text(payload: Mapping[str, JsonValue], key: str) -> str:
    value = _required_text(payload, key)
    if not value:
        raise ValueError(f"{key!r} must not be empty")
    return value


def _optional_text(payload: Mapping[str, JsonValue], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not as_str(value):
        raise ValueError(f"{key!r} must be a string or null")
    text = value.strip()
    return text or None


def _optional_file(payload: Mapping[str, JsonValue]) -> str | None:
    value = payload.get("file")
    if value is None:
        return None
    if not as_str(value):
        raise ValueError("'file' must be a string or null")
    if _is_absolute_path_text(value):
        raise ValueError("'file' must be relative to the project root")
    return value


def _optional_positive_int(payload: Mapping[str, JsonValue], key: str) -> int | None:
    value = payload.get(key)
    if value is None:
        return None
    if not as_int(value) or value < 1:
        raise ValueError(f"{key!r} must be a positive integer or null")
    return value


def _severity_field(payload: Mapping[str, JsonValue]) -> Severity:
    value = payload.get("severity")
    if not as_str(value):
        raise ValueError("'severity' must be 'error', 'warning', or 'info'")
    return known_value(value, _SEVERITY_VALUES, error="'severity' must be 'error', 'warning', or 'info'")


def _module_path_field(payload: Mapping[str, JsonValue]) -> list[str]:
    value = payload.get("module_path")
    if not as_json_array(value):
        raise ValueError("'module_path' must be a list of strings")
    segments: list[str] = []
    for segment in value:
        if not as_str(segment):
            raise ValueError("'module_path' must be a list of strings")
        segments.append(segment)
    return segments


class BaselineEntryPayload(TypedDict):
    """The stored shape of one accepted finding.

    Every key is written, so ``None`` marks a field the finding does not carry.
    A baseline an older build wrote may omit the stable discriminators; that is
    a property of the document being decoded, not of this shape.
    """

    identity: str
    analyzer: str
    kind: str
    severity: Severity
    module_path: Sequence[str]
    message: str
    file: str | None
    line: int | None
    rule_id: str | None
    symbol: str | None
    context: str | None


class BaselineDocument(TypedDict):
    """The stored shape of a baseline file."""

    schema_version: int
    generated_by: str
    created: str
    entries: Sequence[BaselineEntryPayload]


def _decode_entry_payload(payload: Mapping[str, JsonValue]) -> BaselineEntryPayload:
    """One accepted finding, validated once into its stored shape."""
    return BaselineEntryPayload(
        identity=_non_empty_text(payload, "identity"),
        analyzer=_required_text(payload, "analyzer"),
        kind=_required_text(payload, "kind"),
        severity=_severity_field(payload),
        module_path=_module_path_field(payload),
        file=_optional_file(payload),
        line=_optional_positive_int(payload, "line"),
        message=_required_text(payload, "message"),
        rule_id=_optional_text(payload, "rule_id"),
        symbol=_optional_text(payload, "symbol"),
        context=_optional_text(payload, "context"),
    )


def _entry(payload: BaselineEntryPayload) -> BaselineEntry:
    return BaselineEntry(
        identity=payload["identity"],
        analyzer=payload["analyzer"],
        kind=payload["kind"],
        severity=payload["severity"],
        module_path=tuple(payload["module_path"]),
        file=payload["file"],
        line=payload["line"],
        message=payload["message"],
        rule_id=payload["rule_id"],
        symbol=payload["symbol"],
        context=payload["context"],
    )


@dataclass(frozen=True, slots=True)
class BaselineEntry:
    """One accepted finding, with only the fields a baseline needs."""

    identity: str
    analyzer: str
    kind: str
    severity: Severity
    module_path: tuple[str, ...]
    file: str | None
    line: int | None
    message: str
    #: Stable discriminators used to recognize a moved finding. A field the
    #: stored entry does not carry (an older baseline) cannot discriminate.
    rule_id: str | None = None
    symbol: str | None = None
    context: str | None = None

    def __post_init__(self) -> None:
        _validate_entry(self)

    @property
    def module(self) -> str:
        return ".".join(self.module_path)

    def to_dict(self) -> JsonObject:
        return {
            "identity": self.identity,
            "analyzer": self.analyzer,
            "kind": self.kind,
            "severity": self.severity,
            "module_path": list(self.module_path),
            "file": self.file,
            "line": self.line,
            "message": self.message,
            "rule_id": self.rule_id,
            "symbol": self.symbol,
            "context": self.context,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, JsonValue]) -> BaselineEntry:
        return _entry(_decode_entry_payload(payload))


def _reject_duplicate_identities(entries: Sequence[BaselineEntry]) -> None:
    seen: set[str] = set()
    for entry in entries:
        if entry.identity in seen:
            raise ValueError(f"duplicate identity {entry.identity!r}")
        seen.add(entry.identity)


def _validate_entry(entry: BaselineEntry) -> None:
    """Reject an entry that cannot be written to a baseline document."""
    # A caller can construct the dataclass directly, so the fields are read
    # through a typed mapping to get an untyped view. Reading them directly
    # narrows each field back to its declared type and makes the checks below
    # unreachable as far as Pyright is concerned.
    fields: Mapping[str, JsonValue] = {
        "identity": entry.identity,
        "severity": entry.severity,
        "line": entry.line,
        "file": entry.file,
        "rule_id": entry.rule_id,
        "symbol": entry.symbol,
        "context": entry.context,
    }
    identity = fields["identity"]
    severity = fields["severity"]
    line = fields["line"]
    file = fields["file"]
    if not isinstance(identity, str) or not identity:
        raise ValueError("'identity' must be a non-empty string")
    if not isinstance(severity, str) or severity not in SEVERITIES:
        raise ValueError("'severity' must be 'error', 'warning', or 'info'")
    if line is not None and (isinstance(line, bool) or not isinstance(line, int) or line < 1):
        raise ValueError("'line' must be a positive integer or null")
    if file is not None and not isinstance(file, str):
        raise ValueError("'file' must be a string or null")
    if isinstance(file, str) and _is_absolute_path_text(file):
        raise ValueError("'file' must be relative to the project root")
    for name in ("rule_id", "symbol", "context"):
        value = fields[name]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name!r} must be a string or null")


@dataclass(frozen=True, slots=True)
class Baseline:
    """A versioned, sorted collection of accepted findings."""

    generated_by: str
    created: str
    entries: tuple[BaselineEntry, ...]
    schema_version: int = BASELINE_SCHEMA_VERSION

    @classmethod
    def create(
        cls,
        entries: Iterable[BaselineEntry],
        *,
        generated_by: str,
        created: str,
    ) -> Baseline:
        ordered = tuple(sorted(entries, key=lambda entry: entry.identity))
        _reject_duplicate_identities(ordered)
        return cls(generated_by=generated_by, created=created, entries=ordered)

    def to_dict(self) -> JsonObject:
        return {
            "schema_version": self.schema_version,
            "generated_by": self.generated_by,
            "created": self.created,
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass(frozen=True, slots=True)
class BaselineDiffEntry:
    """One finding in a baseline comparison.

    The current entry is flattened into the fields. ``previous_*`` fields are
    populated only when the match crossed a site or a severity boundary.
    """

    status: BaselineStatus
    identity: str
    analyzer: str
    kind: str
    severity: Severity
    module_path: tuple[str, ...]
    file: str | None
    line: int | None
    message: str
    previous_file: str | None = None
    previous_line: int | None = None
    previous_severity: Severity | None = None

    @property
    def module(self) -> str:
        return ".".join(self.module_path)


@dataclass(frozen=True, slots=True)
class BaselineDiff:
    """The five categories a baseline comparison reports."""

    unchanged: tuple[BaselineDiffEntry, ...] = ()
    moved: tuple[BaselineDiffEntry, ...] = ()
    changed: tuple[BaselineDiffEntry, ...] = ()
    added: tuple[BaselineDiffEntry, ...] = ()
    stale: tuple[BaselineDiffEntry, ...] = ()

    @property
    def reported(self) -> tuple[BaselineDiffEntry, ...]:
        """Every non-unchanged entry, grouped by category."""
        return (*self.changed, *self.added, *self.moved, *self.stale)

    def count(self, status: BaselineStatus) -> int:
        if status == "unchanged":
            return len(self.unchanged)
        if status == "moved":
            return len(self.moved)
        if status == "changed":
            return len(self.changed)
        if status == "added":
            return len(self.added)
        return len(self.stale)


def _diff_entry(
    entry: BaselineEntry,
    status: BaselineStatus,
    *,
    previous: BaselineEntry | None = None,
    previous_severity: Severity | None = None,
) -> BaselineDiffEntry:
    return BaselineDiffEntry(
        status=status,
        identity=entry.identity,
        analyzer=entry.analyzer,
        kind=entry.kind,
        severity=entry.severity,
        module_path=entry.module_path,
        file=entry.file,
        line=entry.line,
        message=entry.message,
        previous_file=None if previous is None else previous.file,
        previous_line=None if previous is None else previous.line,
        previous_severity=previous_severity,
    )


def _secondary_matches(stored: BaselineEntry, current: BaselineEntry) -> bool:
    """Whether *stored* could be the same finding as *current* at a new site.

    The message is deliberately absent: analyzers reword their text between
    releases, and a reworded finding at the same place is the same defect. The
    stable discriminators are the analyzer, kind, module path, rule id, and the
    symbol/context the finding is about.
    """
    if (stored.analyzer, stored.kind, stored.module_path) != (current.analyzer, current.kind, current.module_path):
        return False
    # An entry written before a field existed carries nothing for it, so the
    # field cannot rule the match out. A newer entry can still disagree.
    for stored_value, current_value in (
        (stored.rule_id, current.rule_id),
        (stored.symbol, current.symbol),
        (stored.context, current.context),
    ):
        if stored_value is not None and stored_value != current_value:
            return False
    return True


def _sorted_diff(entries: Iterable[BaselineDiffEntry]) -> tuple[BaselineDiffEntry, ...]:
    return tuple(sorted(entries, key=lambda entry: entry.identity))


def diff_baseline(baseline: Baseline, current: Sequence[BaselineEntry]) -> BaselineDiff:
    """Compare a baseline with the findings of the current run.

    Identity wins. An unmatched current entry is recognized as moved only when
    exactly one unmatched baseline entry could be the same finding at a new
    site (same analyzer, kind, module path, and any recorded rule id, symbol,
    or context), and that baseline entry makes no other claim. An ambiguous
    secondary match is reported as added and stale, never guessed.
    """
    baseline_by_id = {entry.identity: entry for entry in baseline.entries}
    current_by_id = {entry.identity: entry for entry in current}

    unchanged: list[BaselineDiffEntry] = []
    moved: list[BaselineDiffEntry] = []
    changed: list[BaselineDiffEntry] = []
    matched_baseline: set[str] = set()
    matched_current: set[str] = set()

    for identity, current_entry in current_by_id.items():
        previous = baseline_by_id.get(identity)
        if previous is None:
            continue
        matched_baseline.add(identity)
        matched_current.add(identity)
        if _SEVERITY_RANK[current_entry.severity] > _SEVERITY_RANK[previous.severity]:
            changed.append(
                _diff_entry(
                    current_entry,
                    "changed",
                    previous=previous,
                    previous_severity=previous.severity,
                )
            )
        elif current_entry.file != previous.file or current_entry.line != previous.line:
            moved.append(_diff_entry(current_entry, "moved", previous=previous))
        else:
            unchanged.append(_diff_entry(current_entry, "unchanged"))

    unmatched_baseline = [entry for entry in baseline.entries if entry.identity not in matched_baseline]
    unmatched_current = [entry for entry in current_by_id.values() if entry.identity not in matched_current]
    candidates_by_current = {
        entry.identity: [candidate for candidate in unmatched_baseline if _secondary_matches(candidate, entry)]
        for entry in unmatched_current
    }
    # A baseline entry claimed by two current entries cannot decide which one
    # moved, so neither claim is used.
    claims: dict[str, list[BaselineEntry]] = {}
    for entry in unmatched_current:
        candidates = candidates_by_current[entry.identity]
        if len(candidates) == 1:
            claims.setdefault(candidates[0].identity, []).append(entry)

    added: list[BaselineDiffEntry] = []
    for entry in unmatched_current:
        candidates = candidates_by_current[entry.identity]
        if len(candidates) == 1 and len(claims[candidates[0].identity]) == 1:
            previous = candidates[0]
            matched_baseline.add(previous.identity)
            moved.append(_diff_entry(entry, "moved", previous=previous))
        else:
            added.append(_diff_entry(entry, "added"))

    stale = [_diff_entry(entry, "stale") for entry in baseline.entries if entry.identity not in matched_baseline]

    return BaselineDiff(
        unchanged=_sorted_diff(unchanged),
        moved=_sorted_diff(moved),
        changed=_sorted_diff(changed),
        added=_sorted_diff(added),
        stale=_sorted_diff(stale),
    )


def baseline_fails(diff: BaselineDiff, fail_on: BaselineFailOn) -> bool:
    """Whether the added or changed entries cross the fail-on threshold.

    Stale, moved, and unchanged entries never fail a run. A severity decrease
    is not a change, so it cannot fail either.
    """
    if fail_on == "none":
        return False
    for entry in (*diff.added, *diff.changed):
        if fail_on == "any":
            return True
        rank = _SEVERITY_RANK[entry.severity]
        if fail_on == "warning" and rank >= _SEVERITY_RANK["warning"]:
            return True
        if fail_on == "error" and rank >= _SEVERITY_RANK["error"]:
            return True
    return False


def relative_source_file(file: str | None, project_root: Path) -> str | None:
    """Normalize a finding's source file against the project root.

    A file inside the root becomes a POSIX relative path. A file outside the
    root, or a path that cannot be resolved, keeps only its name. An absent
    file stays ``None``. The result is never absolute.
    """
    text = (file or "").strip()
    if not text:
        return None
    root = project_root.expanduser().resolve()
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        windows_path = PureWindowsPath(text)
        if windows_path.is_absolute():
            # A Windows absolute path read on another platform must not become
            # a path under the project root.
            return windows_path.name or None
        candidate = root / candidate
    try:
        relative = candidate.resolve().relative_to(root)
    except (OSError, ValueError):
        return candidate.name or None
    return relative.as_posix()


def _decode_document(payload: JsonValue, *, path: Path) -> BaselineDocument:
    """A baseline document, validated once into its stored shape."""
    if not as_json_object(payload):
        raise BaselineInvalidError(f"Baseline {path} must contain a JSON object.")

    version = payload.get("schema_version")
    if not as_int(version) or version != BASELINE_SCHEMA_VERSION:
        raise BaselineInvalidError(
            f"Baseline {path} uses schema version {version!r}, but this version of SattLint supports "
            f"{BASELINE_SCHEMA_VERSION}. Remove or replace the file with a baseline written by this version."
        )
    raw_entries = payload.get("entries")
    if not as_json_array(raw_entries):
        raise BaselineInvalidError(f"Baseline {path}: 'entries' must be a list.")

    entries: list[BaselineEntryPayload] = []
    for index, item in enumerate(raw_entries):
        if not as_json_object(item):
            raise BaselineInvalidError(f"Baseline {path}: entry {index} must be an object.")
        try:
            entries.append(_decode_entry_payload(item))
        except ValueError as exc:
            raise BaselineInvalidError(f"Baseline {path}: entry {index} is invalid: {exc}") from exc

    return BaselineDocument(
        schema_version=version,
        generated_by=_document_text(payload, "generated_by", path=path),
        created=_document_text(payload, "created", path=path),
        entries=entries,
    )


def load_baseline(path: str | Path) -> Baseline:
    """Read and validate a baseline document.

    A missing file, a directory, malformed JSON, an unknown schema version, or
    a wrong field type is an error. An empty baseline is valid but must be
    written as an explicit document.
    """
    resolved = Path(path).expanduser()
    if not resolved.exists():
        raise BaselineNotFoundError(resolved)
    if resolved.is_dir():
        raise BaselineInvalidError(f"Baseline path {resolved} is a directory, not a file.")
    try:
        with resolved.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except OSError as exc:
        raise BaselineInvalidError(f"Baseline {resolved} could not be read: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise BaselineInvalidError(f"Baseline {resolved} is not valid UTF-8: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BaselineInvalidError(f"Baseline {resolved} is not valid JSON: {exc}") from exc

    document = _decode_document(payload, path=resolved)
    ordered = tuple(sorted((_entry(entry) for entry in document["entries"]), key=lambda entry: entry.identity))
    try:
        _reject_duplicate_identities(ordered)
    except ValueError as exc:
        raise BaselineInvalidError(f"Baseline {resolved}: {exc}") from exc
    return Baseline(
        generated_by=document["generated_by"],
        created=document["created"],
        entries=ordered,
        schema_version=document["schema_version"],
    )


def _document_text(document: Mapping[str, JsonValue], key: str, *, path: Path) -> str:
    value = document.get(key)
    if not as_str(value) or not value.strip():
        raise BaselineInvalidError(f"Baseline {path}: {key!r} must be a non-empty string.")
    return value


def _atomic_write_json(path: Path, payload: JsonObject) -> None:
    """Write through a unique temp file in the same directory, then replace."""
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except (OSError, TypeError, ValueError):
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def save_baseline(baseline: Baseline, path: str | Path) -> Path:
    """Write a baseline atomically, sorted by identity.

    A directory target is rejected before anything is written. The returned
    path is the one that was written.
    """
    target = Path(path).expanduser()
    if target.exists() and target.is_dir():
        raise BaselineWriteError(f"Baseline path {target} is a directory, not a file.")
    ordered = tuple(sorted(baseline.entries, key=lambda entry: entry.identity))
    try:
        _reject_duplicate_identities(ordered)
        for entry in ordered:
            _validate_entry(entry)
    except ValueError as exc:
        raise BaselineWriteError(str(exc)) from exc
    document = replace(baseline, entries=ordered).to_dict()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(target, document)
    except (OSError, TypeError, ValueError) as exc:
        raise BaselineWriteError(f"Baseline {target} could not be written: {exc}") from exc
    return target


__all__ = [
    "BASELINE_FILENAME",
    "BASELINE_SCHEMA_VERSION",
    "Baseline",
    "BaselineDiff",
    "BaselineDiffEntry",
    "BaselineEntry",
    "BaselineError",
    "BaselineFailOn",
    "BaselineInvalidError",
    "BaselineNotFoundError",
    "BaselineStatus",
    "BaselineWriteError",
    "baseline_fails",
    "diff_baseline",
    "load_baseline",
    "relative_source_file",
    "save_baseline",
    "utc_now_iso",
]
