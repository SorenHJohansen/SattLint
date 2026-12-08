# pyright: reportPrivateUsage=false
# The UI modules share private helpers by design, and the setup mixin assigns
# these module-level functions as class attributes rather than calling them.

"""Label and status text for the Setup view and the session output header."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from rich.text import Text

from ..config.types import ConfigDict, ConfigPathValue
from ..utils.terminal_text import sanitize_terminal_label
from ._app_textual_shared import (
    _SetupTargetCandidate,
    _stringify_list_values,
    discover_setup_target_candidates,
)

_OUTPUT_TITLE_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸")
_OUTPUT_TITLE_SPINNER_INTERVAL_SECONDS = 0.1
_DEFAULT_SESSION_OUTPUT_RETENTION_LINES = 4000
_SETUP_VALUE_STYLE = "bold #001ba3"
_SETUP_DETAIL_STYLE = "#58787e"


class _SetupDisplayHost(Protocol):
    """The app state and seams the setup display helpers read."""

    _cfg: ConfigDict
    _setup_candidate_index: int
    _summarize_targets_fn: Callable[[ConfigDict], str]
    _busy: bool
    _active_job_label: str | None
    _active_job_action_id: str | None
    _active_job_started_at: float | None
    _session_output_dropped_line_count: int
    _setup_candidate_cache: tuple[tuple[object, ...], tuple[_SetupTargetCandidate, ...]] | None
    _project_scan_errors: tuple[str, ...]
    _cancel_requested: bool

    @property
    def _dirty(self) -> bool: ...

    @_dirty.setter
    def _dirty(self, value: bool) -> None: ...

    def _setup_candidates(self) -> tuple[_SetupTargetCandidate, ...]: ...
    def _configured_target_names(self) -> tuple[str, ...]: ...
    def _output_retention_lines(self) -> int: ...
    def _project_loaded(self) -> bool: ...
    def _setup_has_targets(self) -> bool: ...
    def _ordered_selected_analyze_entry_ids(self) -> Sequence[str]: ...


def _setup_value_text(primary: str, secondary: str | None = None) -> Text | str:
    primary_text = sanitize_terminal_label(primary.strip())
    secondary_text = sanitize_terminal_label(secondary.strip()) if secondary is not None else ""
    text = Text()
    text.append(primary_text, style=_SETUP_VALUE_STYLE)
    if secondary_text:
        text.append(f"\n{secondary_text}", style=_SETUP_DETAIL_STYLE)
    return text


def _setup_path_text(value: str, *, empty_label: str = "Not configured") -> Text | str:
    stripped = value.strip()
    if not stripped:
        return empty_label
    normalized = stripped.rstrip("\\/")
    folder_name = re.split(r"[\\/]", normalized)[-1] if normalized else stripped
    return _setup_value_text(folder_name or stripped, stripped)


def _setup_other_dirs_text(values: Sequence[ConfigPathValue]) -> Text | str:
    entries = _stringify_list_values(values)
    if not entries:
        return "No extra libraries"
    folder_word = "folder" if len(entries) == 1 else "folders"
    return _setup_value_text(f"{len(entries)} {folder_word} configured", ", ".join(entries))


def _setup_mode_text(mode: str) -> Text | str:
    normalized_mode = mode.strip().casefold()
    if normalized_mode == "draft":
        return _setup_value_text("Draft mode", ".s and .l files")
    if normalized_mode == "official" or not normalized_mode:
        return _setup_value_text("Official mode", ".x and .z files")
    return _setup_value_text(mode.strip().replace("_", " ").title(), "Custom mode")


def _setup_toggle_text(enabled: bool, *, enabled_detail: str, disabled_detail: str) -> Text | str:
    return _setup_value_text(
        "Enabled" if enabled else "Disabled",
        enabled_detail if enabled else disabled_detail,
    )


def _setup_candidate_signature(cfg: ConfigDict) -> tuple[object, ...]:
    """The configuration inputs a candidate scan depends on."""
    other_dirs = cfg.get("other_lib_dirs") or ()
    return (
        str(cfg.get("mode", "official")),
        str(cfg.get("program_dir", "")),
        str(cfg.get("ABB_lib_dir", "")),
        tuple(str(value) for value in other_dirs),
    )


def _setup_candidates(self: _SetupDisplayHost) -> tuple[_SetupTargetCandidate, ...]:
    signature = _setup_candidate_signature(self._cfg)
    cached = self._setup_candidate_cache
    if cached is not None and cached[0] == signature:
        return cached[1]
    candidates = discover_setup_target_candidates(self._cfg)
    self._setup_candidate_cache = (signature, candidates)
    return candidates


def _selected_setup_candidate(self: _SetupDisplayHost) -> _SetupTargetCandidate | None:
    candidates = self._setup_candidates()
    if not candidates:
        self._setup_candidate_index = 0
        return None
    self._setup_candidate_index %= len(candidates)
    return candidates[self._setup_candidate_index]


def _configured_target_names(self: _SetupDisplayHost) -> tuple[str, ...]:
    return _stringify_list_values(self._cfg.get("analyzed_programs_and_libraries", []))


def _summary_text(self: _SetupDisplayHost) -> str:
    configured_targets = self._configured_target_names()
    if not configured_targets:
        return str(self._summarize_targets_fn(self._cfg))
    return "\n".join(configured_targets)


def _status_text(self: _SetupDisplayHost) -> str:
    parts: list[str] = []
    if not self._project_loaded():
        parts.append("No configuration open")
    else:
        target_count = len(self._configured_target_names())
        if target_count == 1:
            parts.append("1 target configured")
        else:
            parts.append(f"{target_count} targets configured")
    if bool(getattr(self, "_dirty", False)):
        parts.append("Unsaved changes")
    return "   ·   ".join(parts)


def _active_job_text(self: _SetupDisplayHost) -> str | None:
    if not self._busy:
        return None
    label = (self._active_job_label or "").strip()
    return label or None


def _active_job_elapsed_text(self: _SetupDisplayHost) -> str | None:
    started_at = getattr(self, "_active_job_started_at", None)
    if started_at is None:
        return None
    elapsed_seconds = max(0, int(time.monotonic() - float(started_at)))
    minutes, seconds = divmod(elapsed_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _retention_lines_from_table(table: Mapping[str, object] | None) -> int:
    """Read the session output cap, defaulting for a missing or malformed table."""
    if not isinstance(table, dict):
        return _DEFAULT_SESSION_OUTPUT_RETENTION_LINES
    value = table.get("retention_lines", _DEFAULT_SESSION_OUTPUT_RETENTION_LINES)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return _DEFAULT_SESSION_OUTPUT_RETENTION_LINES


def _output_retention_lines(self: _SetupDisplayHost) -> int:
    return _retention_lines_from_table(self._cfg.get("output"))


def _output_retention_note(self: _SetupDisplayHost) -> str:
    dropped_line_count = int(getattr(self, "_session_output_dropped_line_count", 0) or 0)
    if dropped_line_count <= 0:
        return ""
    return f" - retaining last {self._output_retention_lines()} lines"


def _analyze_note_text(self: _SetupDisplayHost) -> str:
    if self._busy and self._active_job_action_id == "action-analyze":
        if bool(getattr(self, "_cancel_requested", False)):
            return (
                "Cancelling the run. The analysis process is being stopped and the app stays responsive; "
                "Quit is also available."
            )
        return (
            "Selected analyses are running. Live output is shown in the Run log below. "
            "Choose Cancel run (Esc) to stop it, or Quit to stop it and leave."
        )
    if self._project_scan_errors:
        return f"Configuration setup error: {self._project_scan_errors[0]}"
    if not self._setup_has_targets():
        return "No analysis targets are configured yet. Add one in Configuration Settings first."
    selected = self._ordered_selected_analyze_entry_ids()
    if not selected:
        return "Select one or more analyzers below to run."
    label = "analyzer" if len(selected) == 1 else "analyzers"
    return f"{len(selected)} {label} selected. Use Run selected analyzers."


__all__ = [
    "_DEFAULT_SESSION_OUTPUT_RETENTION_LINES",
    "_OUTPUT_TITLE_SPINNER_FRAMES",
    "_OUTPUT_TITLE_SPINNER_INTERVAL_SECONDS",
    "_SETUP_DETAIL_STYLE",
    "_SETUP_VALUE_STYLE",
    "_SetupDisplayHost",
    "_active_job_elapsed_text",
    "_active_job_text",
    "_analyze_note_text",
    "_configured_target_names",
    "_output_retention_lines",
    "_output_retention_note",
    "_retention_lines_from_table",
    "_selected_setup_candidate",
    "_setup_candidates",
    "_setup_mode_text",
    "_setup_other_dirs_text",
    "_setup_path_text",
    "_setup_toggle_text",
    "_setup_value_text",
    "_status_text",
    "_summary_text",
]
