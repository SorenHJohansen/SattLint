# pyright: reportPrivateUsage=false, reportUnusedClass=false
# The setup leaves expose their private helpers and shared widget classes for
# the UI to share by design, and the app imports the conditional mixin rather
# than this module using it.

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from textual.css.query import NoMatches, WrongType

from ._app_textual_setup_actions import (
    _activate_view,
    _prompt_setup_value,
    _remove_other_lib_dir,
)
from ._app_textual_setup_display import (
    _OUTPUT_TITLE_SPINNER_FRAMES,
    _OUTPUT_TITLE_SPINNER_INTERVAL_SECONDS,
    _active_job_elapsed_text,
    _active_job_text,
    _analyze_note_text,
    _configured_target_names,
    _output_retention_lines,
    _output_retention_note,
    _selected_setup_candidate,
    _setup_candidates,
    _status_text,
    _summary_text,
)
from ._app_textual_setup_targets import (
    _add_selected_setup_target,
    _add_target_from_path,
    _apply_setup_dir_choice,
    _is_target_configured,
    _mark_setup_changed,
    _open_dir_picker,
    _open_file_browser,
    _open_help_popup,
    _open_raw_file_browser,
    _refresh_setup_settings_labels,
    _refresh_setup_target_list,
    _remove_selected_setup_target,
    _replace_setup_list_value,
    _set_setup_candidate_by_name,
    _setup_has_targets,
    _setup_note_text,
    _show_help_modal,
    _targets_action_allowed,
    _toggle_setup_mode,
    on_list_view_highlighted,
)
from ._app_textual_shared import _CompatStatic, _SetupTargetCandidate

if TYPE_CHECKING:
    from textual.visual import VisualType
    from textual.widgets import ListView


class _UpdatableWidget(Protocol):
    def update(self, content: VisualType, *, layout: bool = True) -> None: ...


class _IntervalTimer(Protocol):
    def pause(self) -> None: ...
    def resume(self) -> None: ...


class _SetupOutputHost(Protocol):
    """The app state and seams the session output title helpers act on."""

    _busy: bool
    _active_job_action_id: str | None
    _output_title_spinner_frame_index: int
    _output_title_spinner_timer: _IntervalTimer | None
    _output_title_spinner_running: bool

    def _active_job_text(self) -> str | None: ...
    def _active_job_elapsed_text(self) -> str | None: ...
    def _output_retention_note(self) -> str: ...
    def _refresh_status_progress(self) -> None: ...
    def _output_title_spinner_frame(self) -> str | None: ...
    def _output_title_text(self) -> str: ...
    def _advance_output_title_spinner(self) -> None: ...
    def query_one(self, selector: str, expect_type: type[_UpdatableWidget]) -> _UpdatableWidget: ...
    def set_interval(
        self,
        interval: float,
        callback: Callable[[], None],
        *,
        pause: bool = False,
    ) -> _IntervalTimer: ...


def _output_title_spinner_frame(self: _SetupOutputHost) -> str | None:
    if not self._busy or self._active_job_action_id != "action-analyze":
        return None
    frame_index = int(getattr(self, "_output_title_spinner_frame_index", 0))
    return _OUTPUT_TITLE_SPINNER_FRAMES[frame_index % len(_OUTPUT_TITLE_SPINNER_FRAMES)]


def _output_title_text(self: _SetupOutputHost) -> str:
    active_job_text = self._active_job_text()
    if active_job_text is None:
        return f"Session output{self._output_retention_note()}"
    spinner_frame = self._output_title_spinner_frame()
    elapsed_text = self._active_job_elapsed_text()
    elapsed_suffix = f" ({elapsed_text})" if elapsed_text is not None else ""
    if spinner_frame is None:
        return f"Session output - {active_job_text} in progress{elapsed_suffix}{self._output_retention_note()}"
    return (
        f"Session output {spinner_frame} - {active_job_text} in progress{elapsed_suffix}{self._output_retention_note()}"
    )


def _advance_output_title_spinner(self: _SetupOutputHost) -> None:
    if not self._busy or self._active_job_action_id != "action-analyze":
        return
    frame_index = int(getattr(self, "_output_title_spinner_frame_index", 0)) + 1
    self._output_title_spinner_frame_index = frame_index
    self._refresh_status_progress()
    try:
        self.query_one("#output-title", _CompatStatic).update(self._output_title_text())
    except (NoMatches, WrongType):
        return


def _sync_output_title_spinner(self: _SetupOutputHost) -> None:
    spinner_timer = getattr(self, "_output_title_spinner_timer", None)
    animate_spinner = self._busy and self._active_job_action_id == "action-analyze"
    created_timer = spinner_timer is None
    if spinner_timer is None:
        spinner_timer = self.set_interval(
            _OUTPUT_TITLE_SPINNER_INTERVAL_SECONDS,
            self._advance_output_title_spinner,
            pause=not animate_spinner,
        )
        self._output_title_spinner_timer = spinner_timer
    was_animating = bool(getattr(self, "_output_title_spinner_running", False))
    if animate_spinner:
        if not was_animating:
            self._output_title_spinner_frame_index = 0
            if not created_timer:
                spinner_timer.resume()
        self._output_title_spinner_running = True
        return
    self._output_title_spinner_frame_index = 0
    self._output_title_spinner_running = False
    if was_animating:
        spinner_timer.pause()


if TYPE_CHECKING:

    class _TextualSetupMixin:
        def _setup_candidates(self) -> tuple[_SetupTargetCandidate, ...]: ...
        def _selected_setup_candidate(self) -> _SetupTargetCandidate | None: ...
        def _configured_target_names(self) -> tuple[str, ...]: ...
        def _summary_text(self) -> str: ...
        def _status_text(self) -> str: ...
        def _active_job_text(self) -> str | None: ...
        def _active_job_elapsed_text(self) -> str | None: ...
        def _output_title_spinner_frame(self) -> str | None: ...
        def _output_title_text(self) -> str: ...
        def _output_retention_note(self) -> str: ...
        def _output_retention_lines(self) -> int: ...
        def _advance_output_title_spinner(self) -> None: ...
        def _sync_output_title_spinner(self) -> None: ...
        def _analyze_note_text(self) -> str: ...
        def _is_target_configured(self, target_name: str) -> bool: ...
        def _set_setup_candidate_by_name(self, target_name: str) -> None: ...
        def _mark_setup_changed(self, message: str, *, reset_candidate_selection: bool = False) -> None: ...
        def _replace_setup_list_value(
            self,
            field_key: str,
            values: list[str],
            *,
            message: str,
            reset_candidate_selection: bool = False,
        ) -> None: ...
        def _setup_note_text(self) -> str: ...
        def _refresh_setup_target_list(self) -> None: ...
        def _refresh_setup_settings_labels(self) -> None: ...
        def on_list_view_highlighted(self, event: ListView.Highlighted) -> None: ...
        def _add_selected_setup_target(self, target_name: str | None = None) -> None: ...
        def _remove_selected_setup_target(self, target_name: str | None = None) -> None: ...
        def _add_target_from_path(self, _selected_path: Path) -> None: ...
        def _open_dir_picker(self, field_key: str, *, label: str, is_list: bool = False) -> None: ...
        def _apply_setup_dir_choice(
            self, field_key: str, selected_path: Path, *, label: str, is_list: bool
        ) -> None: ...
        def _open_file_browser(self) -> None: ...
        def _open_raw_file_browser(self) -> None: ...
        def _open_help_popup(self) -> None: ...
        def _show_help_modal(self, help_text: str) -> None: ...
        def _toggle_setup_mode(self) -> None: ...
        def _setup_has_targets(self) -> bool: ...
        def _targets_action_allowed(self, _action_text: str) -> bool: ...
        def _prompt_setup_value(self, field_key: str, *, label: str, is_list: bool = False) -> None: ...
        def _remove_other_lib_dir(self) -> None: ...
        def _activate_view(self, view_name: str) -> None: ...
else:

    class _TextualSetupMixin:
        """Provides Setup view state and inline editing/tool launch helpers."""

        _setup_candidates = _setup_candidates
        _selected_setup_candidate = _selected_setup_candidate
        _configured_target_names = _configured_target_names
        _summary_text = _summary_text
        _status_text = _status_text
        _active_job_text = _active_job_text
        _active_job_elapsed_text = _active_job_elapsed_text
        _output_title_spinner_frame = _output_title_spinner_frame
        _output_title_text = _output_title_text
        _output_retention_note = _output_retention_note
        _output_retention_lines = _output_retention_lines
        _advance_output_title_spinner = _advance_output_title_spinner
        _sync_output_title_spinner = _sync_output_title_spinner
        _analyze_note_text = _analyze_note_text
        _is_target_configured = _is_target_configured
        _set_setup_candidate_by_name = _set_setup_candidate_by_name
        _mark_setup_changed = _mark_setup_changed
        _replace_setup_list_value = _replace_setup_list_value
        _setup_note_text = _setup_note_text
        _refresh_setup_target_list = _refresh_setup_target_list
        _refresh_setup_settings_labels = _refresh_setup_settings_labels
        on_list_view_highlighted = on_list_view_highlighted
        _add_selected_setup_target = _add_selected_setup_target
        _remove_selected_setup_target = _remove_selected_setup_target
        _add_target_from_path = _add_target_from_path
        _open_dir_picker = _open_dir_picker
        _apply_setup_dir_choice = _apply_setup_dir_choice
        _open_file_browser = _open_file_browser
        _open_raw_file_browser = _open_raw_file_browser
        _open_help_popup = _open_help_popup
        _show_help_modal = _show_help_modal
        _toggle_setup_mode = _toggle_setup_mode
        _setup_has_targets = _setup_has_targets
        _targets_action_allowed = _targets_action_allowed
        _prompt_setup_value = _prompt_setup_value
        _remove_other_lib_dir = _remove_other_lib_dir
        _activate_view = _activate_view
