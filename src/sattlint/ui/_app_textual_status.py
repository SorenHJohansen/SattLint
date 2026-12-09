# pyright: reportPrivateUsage=false
# The status helpers share the app's private session state and the progress
# module's human duration formatter by design.

"""View-aware text for the shell's right-hand status segment.

The segment answers the question the active view raises instead of repeating a
single project-wide count. It reads state the shell already holds, such as the
selected run record and the acknowledgements in memory, so a repaint never
rescans the run store.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from ._app_textual_progress import _format_human_duration
from ._app_textual_results import _format_run_timestamp

if TYPE_CHECKING:
    from pathlib import Path

    from ..application.change_review import ChangeReviewOutcome
    from ..application.update_check import UpdateStatus
    from ..config.types import ConfigDict
    from ..runs import RunRecord, RunSummary


class _StatusHost(Protocol):
    """The app state and seams the status text composition reads."""

    _active_view: str
    _cfg: ConfigDict
    _app_settings_unsaved: bool
    _update_status: UpdateStatus | None
    _last_review_outcome: ChangeReviewOutcome | None
    _last_review_output_dir: Path | None
    _results_run_summaries: list[RunSummary]
    _selected_run_record: RunRecord | None
    _results_acknowledged: frozenset[str]

    @property
    def _dirty(self) -> bool: ...

    def _project_loaded(self) -> bool: ...
    def _selected_analyzer_keys(self) -> tuple[str, ...]: ...
    def _configured_target_names(self) -> tuple[str, ...]: ...


def _plural(count: int, singular: str) -> str:
    return singular if count == 1 else f"{singular}s"


def _timestamp_epoch(iso_text: str) -> float | None:
    """A stored run timestamp as a POSIX timestamp, or ``None`` when unreadable."""
    if not iso_text:
        return None
    try:
        moment = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp()


def _last_run_phrase(self: _StatusHost) -> str | None:
    """How long ago the newest known run finished, or how long it took."""
    record = self._selected_run_record
    run: RunRecord | RunSummary | None = record
    if run is None:
        summaries = self._results_run_summaries
        run = summaries[0] if summaries else None
    if run is None:
        return None
    finished_epoch = _timestamp_epoch(run.finished_at)
    if finished_epoch is not None:
        age = max(0.0, time.time() - finished_epoch)
        if age < 60:
            return "last run just now"
        return f"last run {_format_human_duration(age)} ago"
    return None


def _analyze_status_text(self: _StatusHost) -> str:
    analyzers = len(self._selected_analyzer_keys())
    targets = len(self._configured_target_names())
    parts = [
        f"{analyzers} {_plural(analyzers, 'analyzer')} selected",
        f"{targets} {_plural(targets, 'target')}",
    ]
    last_run = _last_run_phrase(self)
    if last_run is not None:
        parts.append(last_run)
    return ", ".join(parts)


def _results_status_text(self: _StatusHost) -> str:
    record = self._selected_run_record
    if record is None:
        return "No run selected"
    findings = record.finding_count
    acknowledged = len(self._results_acknowledged)
    timestamp = _format_run_timestamp(record.finished_at)
    if len(timestamp) >= 16:
        # The run list already carries the date; the status segment keeps the
        # shorter day and time form so the view context fits beside progress.
        timestamp = timestamp[5:16]
    return ", ".join(
        (
            timestamp,
            f"{findings} {_plural(findings, 'finding')}",
            f"{acknowledged} acknowledged",
            record.effective_status,
        )
    )


def _setup_status_text(self: _StatusHost) -> str:
    targets = len(self._configured_target_names())
    mode = str(self._cfg.get("mode", "official")).strip().casefold() or "official"
    parts = [f"{targets} {_plural(targets, 'target')}", f"{mode} mode"]
    if self._dirty:
        parts.append("unsaved changes")
    return ", ".join(parts)


def _settings_status_text(self: _StatusHost) -> str:
    parts = ["Unsaved changes" if self._app_settings_unsaved else "Settings saved"]
    status = self._update_status
    if status is not None and status.checked_at is not None:
        age = max(0.0, time.time() - status.checked_at)
        parts.append(f"checked {_format_human_duration(age)} ago")
    return ", ".join(parts)


def _review_status_text(self: _StatusHost) -> str:
    outcome = self._last_review_outcome
    if outcome is None:
        folder = self._last_review_output_dir
        if folder is None:
            return "No review generated"
        return f"No review generated, output folder {folder}"
    generated = outcome.generated_targets
    failed = outcome.failed_targets
    parts = [f"{generated} {_plural(generated, 'target')} generated"]
    if failed:
        parts.append(f"{failed} {_plural(failed, 'target')} failed")
    parts.append(f"output folder {outcome.output_dir}")
    return ", ".join(parts)


def _status_text(self: _StatusHost) -> str:
    if not self._project_loaded():
        return "No configuration open"
    view = self._active_view
    if view == "results":
        return _results_status_text(self)
    if view == "setup":
        return _setup_status_text(self)
    if view == "settings":
        return _settings_status_text(self)
    if view == "output":
        return _review_status_text(self)
    return _analyze_status_text(self)


if TYPE_CHECKING:

    class _TextualStatusMixin:
        def _status_text(self) -> str: ...
else:

    class _TextualStatusMixin:
        """Provides the view-aware text for the status bar summary segment."""

        _status_text = _status_text


__all__ = ["_TextualStatusMixin"]
