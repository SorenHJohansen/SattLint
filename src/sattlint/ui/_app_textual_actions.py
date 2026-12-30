# pyright: reportPrivateUsage=false, reportUnusedClass=false
# The UI modules share the private widget classes, the analyzer list id prefix,
# the query helpers, and the config narrowing guards by design.

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from concurrent.futures import CancelledError as _FutureCancelledError
from contextlib import redirect_stderr, redirect_stdout, suppress
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol, TypeGuard, overload

from rich.rule import Rule
from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches, WrongType
from textual.widgets import Button, ListItem, ListView, SelectionList

from .. import config as config_module
from ..application.cancellation import AnalysisCancellation
from ..application.prewarm_session import PrewarmCoordinator, ProjectGenerationToken
from ..application.project import startup_cache_diagnostics
from ..config._narrow import is_object_list, is_object_mapping, is_object_sequence
from ..config.analysis import BYTE_LIMIT_CEILINGS, limit_override_notices
from ..config.string_capacities import (
    STRING_CAPACITY_KEYS,
    StringCapacitiesDict,
    validate_string_capacities,
)
from ..config.types import ConfigDict, ConfigMode
from ..core.debug import debug_enabled
from ..project import SattLintProjectFile
from ..project import load_project as _load_project_fn
from ..project.io import (
    SLPROJ_FILENAME as _SLPROJ_FILENAME,
)
from ..project.io import (
    SLPROJ_SUFFIX as _SLPROJ_SUFFIX,
)
from ..project.io import (
    SLPROJ_VERSION as _SLPROJ_VERSION,
)
from ..project.io import (
    init_project as _init_project,
)
from ..project.io import (
    migrate_project as _migrate_project,
)
from ..project.io import (
    save_project as _save_slproj,
)
from ..project.targets import scan_project_targets
from ..project.types import ProjectDict
from ..runs import RunRecord, RunSummary
from ..types import JsonObject, JsonValue
from ..utils.casefolding import casefold_key
from ..utils.terminal_text import sanitize_terminal_label, sanitize_terminal_text
from ._app_textual_progress import _DurationModel, _format_duration_seconds, _load_analysis_duration_model
from ._app_textual_settings import (
    _ANALYSIS_BUTTON_PREFIX,
    _CEILING_BUTTON_PREFIX,
    _INPUT_LIMIT_KEYS,
    _TOKENS_BUTTON_ID,
)
from ._app_textual_shared import (
    _ANALYZER_LIST_ID_PREFIX,
    NO_PROJECT_NOTICE,
    InteractionRequest,
    _CompatStatic,
    _InteractionResponse,
    _query_required,
    _QueryHost,
    _SessionOutputLog,
    _ShellViewState,
    _stringify_list_values,
    _TextualOutput,
)
from ._app_textual_widgets import (
    _ErrorScreen,
    _InteractionPane,
    _NumberPromptScreen,
    _ProjectPickerScreen,
    _saved_configuration_paths,
)

if TYPE_CHECKING:
    from textual.events import Click
    from textual.screen import Screen
    from textual.visual import VisualType
    from textual.widget import Widget

    from ..application.change_review import ChangeReviewOutcome
    from ._app_textual_results import _ModuleNavigation, _ModuleSelection

_SELECTION_LIST_TYPE: type[SelectionList[str]] = SelectionList

_TARGET_HEADER_RE = re.compile(r"^===\s*Target:\s*(?P<name>.+?)\s*===\s*$")
_PHASE_HEADER_RE = re.compile(r"^\[(?P<index>\d+)/(?P<total>\d+)\]\s+(?P<label>.+)$")
_NUMBERED_ITEM_RE = re.compile(r"^(?P<indent>\s*)(?P<number>\d+)\.\s+(?P<label>.+)$")

# Marker printed by the shared analysis pipeline right before the exception text of
# a target that failed to load. The UI surfaces the following output as an error popup.
_TARGET_LOAD_ERROR_MARKER = "? Failed to load target:"

_LOGGER = logging.getLogger(__name__)

_OUTPUT_ACCENT = "#001ba3"
_OUTPUT_MUTED = "#24505f"
_OUTPUT_RULE = "#0077b3"
_OUTPUT_WARNING = "#8a5a00"
_OUTPUT_SUCCESS = "#236d36"
_OUTPUT_DANGER = "#8a3b12"

#: The status-line severity levels. The level only changes the color and the
#: short prefix; the message itself stays plain text so a project name or path
#: cannot inject Rich markup or move the cursor.
_STATUS_LEVELS: tuple[str, ...] = ("info", "success", "warning", "error")
_STATUS_LEVEL_PREFIXES: dict[str, str] = {
    "info": "\u00b7 ",
    "success": "\u2713 ",
    "warning": "! ",
    "error": "\u2717 ",
}
_STATUS_LEVEL_STYLES: dict[str, str] = {
    "info": _OUTPUT_MUTED,
    "success": _OUTPUT_SUCCESS,
    "warning": _OUTPUT_WARNING,
    "error": "#a30000",
}

type _ResponseCallback = Callable[[_InteractionResponse], None]
type _PendingInteraction = tuple[InteractionRequest, _ResponseCallback | None]


class _FocusTarget(Protocol):
    """A mounted control the shell can hand focus back to."""

    @property
    def is_mounted(self) -> bool: ...

    def focus(self) -> object: ...


class _ScreenFocus(Protocol):
    """The screen focus API the Tab and Shift+Tab actions use."""

    def focus_next(self) -> object: ...
    def focus_previous(self) -> object: ...


class _WidgetHandle(Protocol):
    """The widget surface the shell reaches through a bare selector query.

    ``query_one`` without an expected type returns a mounted widget whose exact
    class varies by id: a session log for ``#output``, a nav-tab label for a
    ``.nav-tab`` query. This protocol names the members those helpers use so the
    helpers do not fall back to ``Any`` for every one of them.
    """

    @property
    def text(self) -> str: ...

    @property
    def selected_text(self) -> str: ...

    def set_class(self, add: bool, *class_names: str) -> object: ...
    def clear(self) -> object: ...
    def write(self, content: object, *, scroll_end: bool | None = None) -> object: ...
    def scroll_to(self, *, y: int | float, animate: bool) -> object: ...
    def scroll_end(self, *, animate: bool) -> object: ...
    def append_plain_text(self, text: str) -> None: ...


class _ResultsTreeHandle(Protocol):
    """The results tree surface the no-configuration placeholder resets."""

    def reset(self, label: str, *, data: None = None) -> object: ...


class _FindingsWidgetHandle(Protocol):
    """The findings report surface the no-configuration placeholder updates."""

    def update(self, content: VisualType) -> None: ...


class _ActionsHost(_QueryHost, Protocol):
    """The app state and seams the shared action helpers act on."""

    _cfg: ConfigDict
    _app_only_cfg: ConfigDict
    _project: SattLintProjectFile | None
    _project_path: Path | None
    _config_path: Path | None
    _save_config_fn: Callable[[Path, ConfigDict], None]
    _refresh_ast_cache_fn: Callable[..., bool] | None
    _probe_report_cache_fn: Callable[..., bool] | None
    _prewarm_report_cache_fn: Callable[..., bool] | None
    _prewarm_coordinator: PrewarmCoordinator
    _project_generation: int
    _action_run_id: int
    _quit_app_error: type[BaseException]
    _startup_output: str

    @property
    def children(self) -> Sequence[Widget]: ...

    @property
    def focused(self) -> _FocusTarget | None: ...

    @property
    def _dirty(self) -> bool: ...

    @_dirty.setter
    def _dirty(self, value: bool) -> None: ...

    _active_view: str
    _busy: bool
    _quitting: bool
    _plugins_restart_required: bool
    _plugins_operation_running: bool
    _cancel_requested: bool
    _error_modal_active: bool
    _app_settings_unsaved: bool
    _active_cancellation: AnalysisCancellation | None
    _active_job_action_id: str | None
    _active_job_label: str | None
    _active_job_started_at: float | None
    _selected_configured_target: str | None
    _setup_target_names_list: list[str]
    _analyze_help_entry_id: str | None
    _analyze_selected_entry_ids: set[str]

    _active_request: InteractionRequest | None
    _active_request_callback: _ResponseCallback | None
    _interaction_pane: _InteractionPane | None
    _interaction_previous_focus: _FocusTarget | None
    _pending_interactions: deque[_PendingInteraction] | None
    _pending_ui_tasks: set[asyncio.Task[None]] | None

    _last_output_line: str | None
    _session_output_lines: list[str]
    _session_output_dropped_line_count: int
    _pending_error_target_name: str | None
    _last_output_target_name: str | None

    _selected_run_record: RunRecord | None
    _results_run_summaries: list[RunSummary]
    _migration_required: bool
    _edited_analysis_keys: set[str]
    _show_advanced: bool
    _show_run_log: bool
    _status_message: str
    _status_message_level: str
    _last_review_output_dir: Path | None
    _last_review_outcome: ChangeReviewOutcome | None
    _analysis_duration_model: _DurationModel | None
    _project_load_warnings: tuple[str, ...]
    _project_scan_warnings: tuple[str, ...]
    _project_scan_errors: tuple[str, ...]
    _limit_notices: tuple[str, ...]

    @property
    def _results_tree_widget(self) -> _ResultsTreeHandle | None: ...

    @property
    def _results_findings_widget(self) -> _FindingsWidgetHandle | None: ...

    _results_tree_run_id: str | None
    _results_tree_render_key: str | None
    _results_acknowledged: frozenset[str]
    _results_navigation: _ModuleNavigation | None
    _selected_results_module: _ModuleSelection | None

    _VIEW_ACTIONS: ClassVar[dict[str, str]]

    def query_one[WidgetT: Widget](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...

    @overload
    def query(self, selector: str) -> Iterable[Widget]: ...

    @overload
    def query[WidgetT: Widget](self, selector: type[WidgetT]) -> Iterable[WidgetT]: ...

    def call_after_refresh(self, callback: Callable[..., object], *args: object) -> bool: ...
    def call_next(self, callback: Callable[..., object], *args: object) -> None: ...
    def call_from_thread[ReturnT](
        self, callback: Callable[..., ReturnT], *args: object, **kwargs: object
    ) -> ReturnT: ...
    def push_screen[ScreenResultT](
        self,
        screen: Screen[ScreenResultT],
        callback: Callable[[ScreenResultT | None], None] | None = None,
    ) -> object: ...
    def set_focus(self, widget: Widget | None) -> None: ...

    @property
    def screen(self) -> _ScreenFocus: ...

    def copy_to_clipboard(self, text: str) -> None: ...
    def exit(self, result: None = None) -> None: ...

    def _activate_view(self, view_name: str) -> None: ...
    def _view_state(self, view_name: str) -> _ShellViewState: ...
    def _status_text(self) -> str: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _render_status_message(self) -> None: ...
    def _toggle_run_log(self) -> None: ...
    def _refresh_status_progress(self) -> None: ...
    def _reset_analysis_progress(self) -> None: ...
    def _focus_startup_control(self) -> None: ...
    def _output_title_text(self) -> str: ...
    def _sync_output_title_spinner(self) -> None: ...
    def _output_retention_lines(self) -> int: ...
    def _setup_has_targets(self) -> bool: ...
    def _configured_target_names(self) -> tuple[str, ...]: ...
    def _selected_analyzer_keys(self) -> tuple[str, ...]: ...
    def _analyzer_entry_ids(self) -> tuple[str, ...]: ...
    def _seed_analyze_selection(self, analyzers: Sequence[str]) -> None: ...
    def _refresh_analyze_target_warning(self) -> None: ...
    def _refresh_analyze_list(self) -> None: ...
    def _analyze_note_text(self) -> str: ...
    def _refresh_change_review_label(self) -> None: ...
    def _select_all_analyzers(self) -> None: ...
    def _clear_selected_analyzers(self) -> None: ...
    def _persist_analyzer_selection(self) -> bool: ...
    def _run_selected_analyzers(self) -> None: ...
    def _plugins_install_action(self) -> None: ...
    def _plugins_disable_action(self) -> None: ...
    def _plugins_remove_action(self) -> None: ...
    def _plugins_refresh_view(self) -> None: ...
    def _plugins_refresh_buttons(self) -> None: ...
    def _run_generate_change_review(self) -> None: ...
    def _refresh_setup_target_list(self) -> None: ...
    def _refresh_setup_settings_labels(self) -> None: ...
    def _ensure_string_capacity_editor(self) -> None: ...
    def _ensure_input_limits_editor(self) -> None: ...
    def _refresh_input_limit_labels(self) -> None: ...
    def _handle_input_limit_button(self, button_id: str) -> bool: ...
    def _ensure_analysis_settings_editor(self) -> None: ...
    def _ensure_layout_settings_editor(self) -> None: ...
    def _ensure_ceiling_editor(self) -> None: ...
    def _refresh_analysis_setting_labels(self) -> None: ...
    def _refresh_ceiling_labels(self) -> None: ...
    def _handle_analysis_setting_button(self, button_id: str) -> bool: ...
    def _setup_note_text(self) -> str: ...
    def _remove_selected_setup_target(self, target_name: str | None = None) -> None: ...
    def _open_dir_picker(self, field_key: str, *, label: str, is_list: bool = False) -> None: ...
    def _remove_other_lib_dir(self) -> None: ...
    def _toggle_setup_mode(self) -> None: ...
    def _open_file_browser(self) -> None: ...
    def _open_help_popup(self) -> None: ...
    def _handle_string_capacity_button(self, button_id: str) -> bool: ...
    def _refresh_settings_labels(self) -> None: ...
    def _settings_note_text(self) -> str: ...
    def _toggle_app_section_flag(self, key: str, subkey: str, *, label: str) -> None: ...
    def _queue_app_int_prompt(self, key: str, subkey: str, *, label: str) -> None: ...
    def _toggle_app_debug(self) -> None: ...
    def _toggle_update_checks(self) -> None: ...
    def _check_for_updates_now(self) -> None: ...
    def _refresh_results_view(self) -> None: ...
    def _toggle_results_show_empty_analyzers(self) -> None: ...
    def _expand_all_results(self) -> None: ...
    def _collapse_all_results(self) -> None: ...
    def _delete_selected_run(self) -> None: ...

    # The helpers below live in this module; they are part of the host surface
    # because the other helpers call them through ``self``.
    def present_request(self, request: InteractionRequest, on_response_fn: _ResponseCallback | None = None) -> None: ...
    async def present_request_async(self, request: InteractionRequest) -> _InteractionResponse: ...
    def _schedule_ui_coroutine(
        self,
        coroutine_factory: Callable[[], Coroutine[object, object, None]],
        *,
        fallback_fn: Callable[[], None] | None = None,
    ) -> None: ...
    def _complete_request(self, request: InteractionRequest, response: _InteractionResponse) -> None: ...
    def _resolve_request(self, request: InteractionRequest, response: _InteractionResponse) -> None: ...
    def _refresh_summary(self) -> None: ...
    def _set_active_action(self, action_id: str | None) -> None: ...
    def _clear_output_widget(self, output_widget: _WidgetHandle) -> None: ...
    def _append_output_line_to_widget(
        self, output_widget: _WidgetHandle, line_text: str, *, previous_line: str | None
    ) -> str: ...
    def _trim_session_output_lines(self) -> int: ...
    def _rebuild_output_widget(self, output_widget: _WidgetHandle) -> None: ...
    def _capture_error_modal_output(self, text: str) -> str | None: ...
    def _show_error_modal(self, title: str, message: str) -> None: ...
    def _on_error_modal_closed(self, _result: None = None) -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None: ...
    def _emit_output_from_thread(self, text: str) -> None: ...
    def _clear_session_output(self) -> None: ...
    def _clear_output_and_refocus(self) -> None: ...
    def _finish_action(
        self,
        dirty: bool = False,
        *,
        clear_dirty_on_success: bool = False,
        failed: bool = False,
        run_id: int | None = None,
    ) -> None: ...
    def _handle_toolbar_action(self, button_id: str) -> None: ...
    def _interaction_screen_active(self) -> bool: ...
    def _project_loaded(self) -> bool: ...
    def _focus_setup_start_control(self) -> None: ...
    def _interaction_locked(self) -> bool: ...
    def _refresh_project_scan(self) -> None: ...
    def _toggle_advanced(self) -> None: ...
    def _load_project_object(self, project: SattLintProjectFile, *, prompt_migration: bool = True) -> None: ...
    def _apply_loaded_project(self, project: SattLintProjectFile) -> None: ...
    def _advance_project_generation(self) -> int: ...
    def _schedule_project_metadata(self) -> None: ...
    def _apply_project_metadata(
        self,
        token: ProjectGenerationToken,
        warnings: tuple[str, ...],
        errors: tuple[str, ...],
        limit_notices: tuple[str, ...],
        duration_model: _DurationModel | None,
        diagnostics_line: str | None,
    ) -> None: ...
    def _schedule_project_prewarm(self) -> None: ...
    def _start_project_prewarm_action(
        self,
        project_path: Path | None,
        cfg: ConfigDict,
        selected_keys: tuple[str, ...],
        token: ProjectGenerationToken | None = None,
    ) -> None: ...
    def _refresh_ast_cache_action(self) -> None: ...
    def _open_project_browser(self, *, auto_open_single: bool = True) -> None: ...
    def _load_configuration_path(self, path: Path) -> bool: ...
    def _auto_open_only_configuration(self) -> bool: ...
    def _confirm_delete_configuration(self, path: Path) -> None: ...
    def _new_project(self) -> None: ...
    def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
    def _show_setup_no_project(self) -> None: ...
    def _show_results_no_project(self) -> None: ...
    def _show_results_no_project_state(self) -> None: ...
    def _request_quit_shell(self) -> None: ...
    def _request_cancel_active_action(self) -> None: ...
    def _start_action_thread(self, work: Callable[[], None], *, label: str, action_id: str) -> threading.Thread: ...
    def _start_action(
        self,
        label: str,
        action_fn: Callable[..., None],
        *,
        action_id: str,
        marks_dirty: bool = False,
        clear_dirty_on_success: bool = False,
        cancellable: bool = False,
    ) -> None: ...
    def _refresh_view(self) -> None: ...
    def _invalidate_results_run_cache(self) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _refresh_analysis_duration_model(self) -> None: ...


def _discard_output(_message: str) -> None:
    """Swallow output for background work that must stay silent."""
    return None


def _styled_output_text(*segments: tuple[str, str]) -> Text:
    text = Text()
    for segment, style in segments:
        text.append(segment, style=style)
    return text


def _label_value_renderable(label: str, value: str, *, value_style: str = _OUTPUT_ACCENT) -> Text:
    return _styled_output_text((f"{label}: ", f"bold {_OUTPUT_MUTED}"), (value, value_style))


def _render_output_line(line_text: str) -> Text | Rule | str:
    stripped = line_text.strip()
    if not stripped:
        return ""

    target_match = _TARGET_HEADER_RE.match(stripped)
    if target_match is not None:
        target_name = target_match.group("name")
        return Rule(
            _styled_output_text(("Library ", f"bold {_OUTPUT_MUTED}"), (target_name, f"bold {_OUTPUT_ACCENT}")),
            style=_OUTPUT_RULE,
        )

    phase_match = _PHASE_HEADER_RE.match(stripped)
    if phase_match is not None:
        return Rule(
            _styled_output_text(
                (
                    f"[{phase_match.group('index')}/{phase_match.group('total')}] ",
                    f"bold {_OUTPUT_MUTED}",
                ),
                (phase_match.group("label"), f"bold {_OUTPUT_ACCENT}"),
            ),
            style=_OUTPUT_MUTED,
        )

    if stripped.startswith("Validation warnings"):
        return _styled_output_text((stripped, f"bold {_OUTPUT_WARNING}"))

    if stripped.startswith("Report:"):
        return _styled_output_text((stripped, f"bold {_OUTPUT_MUTED}"))

    if stripped.startswith("Status:"):
        status_value = stripped.partition(":")[2].strip()
        status_style = _OUTPUT_SUCCESS if status_value.casefold() == "ok" else _OUTPUT_DANGER
        return _label_value_renderable("Status", status_value, value_style=f"bold {status_style}")

    if stripped.startswith("Issues:"):
        count_text = stripped.partition(":")[2].strip()
        count_style = _OUTPUT_SUCCESS if count_text == "0" else _OUTPUT_DANGER
        return _label_value_renderable("Issues", count_text, value_style=f"bold {count_style}")

    for label in ("Target", "Version", "Last changed", "Selected issue kinds", "Selected entries", "Planned steps"):
        prefix = f"{label}:"
        if stripped.startswith(prefix):
            return _label_value_renderable(label, stripped.partition(":")[2].strip())

    if stripped in {"Moduletype:", "SingleModule:"}:
        return _styled_output_text((line_text, f"bold {_OUTPUT_MUTED}"))

    numbered_match = _NUMBERED_ITEM_RE.match(line_text)
    if numbered_match is not None:
        return _styled_output_text(
            (numbered_match.group("indent"), _OUTPUT_ACCENT),
            (f"{numbered_match.group('number')}. ", f"bold {_OUTPUT_MUTED}"),
            (numbered_match.group("label"), _OUTPUT_ACCENT),
        )

    if stripped.startswith("No ") and stripped.endswith(" found."):
        return _styled_output_text((line_text, f"bold {_OUTPUT_SUCCESS}"))

    stripped_with_indent = line_text.lstrip()
    indent = line_text[: len(line_text) - len(stripped_with_indent)]
    if stripped_with_indent.startswith("- "):
        warning_style = _OUTPUT_WARNING if stripped_with_indent.startswith("- [") else _OUTPUT_MUTED
        body_style = _OUTPUT_WARNING if warning_style == _OUTPUT_WARNING else _OUTPUT_ACCENT
        return _styled_output_text(
            (indent, _OUTPUT_ACCENT),
            ("- ", f"bold {warning_style}"),
            (stripped_with_indent[2:], body_style),
        )

    if stripped_with_indent.startswith("* "):
        return _styled_output_text(
            (indent, _OUTPUT_ACCENT),
            ("* ", f"bold {_OUTPUT_RULE}"),
            (stripped_with_indent[2:], _OUTPUT_ACCENT),
        )

    if line_text.startswith("    "):
        return _styled_output_text((line_text, _OUTPUT_MUTED))

    return _styled_output_text((line_text, _OUTPUT_ACCENT))


def _output_line_needs_gap(line_text: str) -> bool:
    stripped = line_text.strip()
    return bool(_TARGET_HEADER_RE.match(stripped) or _PHASE_HEADER_RE.match(stripped))


def _pending_interaction_queue(
    self: _ActionsHost,
) -> deque[_PendingInteraction]:
    """Requests raised while another interaction owns the screen.

    Completing a queued request with ``None`` made an unseen confirmation look
    like a denial, so requests wait here and are presented in arrival order.
    """
    pending: deque[_PendingInteraction] | None = self._pending_interactions
    if pending is None:
        pending = deque()
        self._pending_interactions = pending
    return pending


def _present_number_request(
    self: _ActionsHost,
    request: InteractionRequest,
    on_response_fn: _ResponseCallback | None,
) -> None:
    """Open a numeric prompt as a centered popup over the current view."""
    previous_focus = self.focused
    self._active_request = request
    self._active_request_callback = on_response_fn
    self._interaction_pane = None
    self._interaction_previous_focus = previous_focus
    self._refresh_shell_state()

    def _on_result(result: _InteractionResponse) -> None:
        if result is None:
            # The pane returns the default on cancel so an async caller still
            # receives a usable value. Do the same while suppressing the
            # synchronous callback, which is how a cancelled request is handled.
            request.cancelled = True
            result = request.default
        self._resolve_request(request, result)

    try:
        self.push_screen(
            _NumberPromptScreen(
                title=sanitize_terminal_text(request.title or "Enter a number"),
                message=sanitize_terminal_text(request.message or "", keep_newlines=True),
                default=request.default or "",
            ),
            _on_result,
        )
    except BaseException:
        self._active_request = None
        self._active_request_callback = None
        self._interaction_previous_focus = None
        self._refresh_shell_state()
        raise


def present_request(
    self: _ActionsHost, request: InteractionRequest, on_response_fn: _ResponseCallback | None = None
) -> None:
    if self._active_request is not None:
        _pending_interaction_queue(self).append((request, on_response_fn))
        return
    if request.kind == "prompt" and request.numeric:
        _present_number_request(self, request, on_response_fn)
        return

    interaction_host = _query_required(self, "#interaction-host", Vertical)

    def _resolve_response(response: _InteractionResponse) -> None:
        self._resolve_request(request, response)

    pane = _InteractionPane(request, submit_response_fn=_resolve_response)
    previous_focus = self.focused
    # Mount before recording the request: a mount that raises must not leave
    # the shell locked behind a request that never reached the screen.
    interaction_host.mount(pane)
    self._active_request = request
    self._active_request_callback = on_response_fn
    self._interaction_pane = pane
    self._interaction_previous_focus = previous_focus
    self._refresh_shell_state()


async def present_request_async(self: _ActionsHost, request: InteractionRequest) -> _InteractionResponse:
    self.present_request(request)
    return await asyncio.wrap_future(request.result_future)


def _track_ui_task(self: _ActionsHost, task: asyncio.Task[None]) -> None:
    pending_ui_tasks: set[asyncio.Task[None]] | None = self._pending_ui_tasks
    if pending_ui_tasks is None:
        pending_ui_tasks = set()
        self._pending_ui_tasks = pending_ui_tasks
    pending_ui_tasks.add(task)

    def _on_task_done(done_task: asyncio.Task[None]) -> None:
        pending_ui_tasks.discard(done_task)
        if done_task.cancelled():
            return
        exception = done_task.exception()
        if exception is not None:
            # The coroutine runs on the UI loop, so report here rather than
            # dropping the failure with the task.
            self._report_error("Action failed", f"Action failed: {exception}")

    task.add_done_callback(_on_task_done)


def _schedule_ui_coroutine(
    self: _ActionsHost,
    coroutine_factory: Callable[[], Coroutine[object, object, None]],
    *,
    fallback_fn: Callable[[], None] | None = None,
) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        if fallback_fn is not None:
            fallback_fn()
        return
    task = loop.create_task(coroutine_factory())
    _track_ui_task(self, task)


def _complete_request(self: _ActionsHost, request: InteractionRequest, response: _InteractionResponse) -> None:
    request.response = response
    if not request.result_future.done():
        request.result_future.set_result(response)


def _resolve_request(self: _ActionsHost, request: InteractionRequest, response: _InteractionResponse) -> None:
    if request is not self._active_request:
        return

    pane = self._interaction_pane
    request_callback = self._active_request_callback
    previous_focus = self._interaction_previous_focus
    self._active_request = None
    self._active_request_callback = None
    self._interaction_pane = None
    self._interaction_previous_focus = None
    if pane is not None:
        pane.remove()
    self._refresh_shell_state()
    self._complete_request(request, response)

    def _resume_after_resolution() -> None:
        if request_callback is not None and not request.cancelled:
            request_callback(response)
        pending = _pending_interaction_queue(self)
        if pending:
            next_request, next_callback = pending.popleft()
            self.present_request(next_request, next_callback)
        elif self._active_request is None and previous_focus is not None and bool(previous_focus.is_mounted):
            # Only take focus back when no other request or callback took the
            # screen; restoring it would otherwise steal focus from the new pane.
            self.call_after_refresh(previous_focus.focus)

    # A request callback commonly opens another screen. Running it inside the
    # interaction pane's message handler registers that screen's dismissal
    # callback on the pane, which this resolution is removing, so the callback
    # would never run. Hand the work back to the app's message loop so the
    # newly opened screen keeps a live requester.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No running app to defer to (direct calls in tests): run inline.
        _resume_after_resolution()
    else:
        self.call_next(_resume_after_resolution)


def _project_display_name(project: SattLintProjectFile) -> str:
    """The label the status bar shows for the open configuration.

    The project file's stem is a display label for a configuration file, not
    a SattLine name, so it folds as text when checked against the project
    suffix and falls back to the folder that holds the file.
    """
    label = project.path.stem.strip()
    if label and casefold_key(label) not in {casefold_key(_SLPROJ_FILENAME), ""}:
        return sanitize_terminal_label(label)
    return sanitize_terminal_label(project.root.name.strip())


def _refresh_summary(self: _ActionsHost) -> None:
    if not tuple(self.children):
        return
    try:
        project_widget = self.query_one("#status-project", _CompatStatic)
    except (NoMatches, WrongType):
        return
    project = self._project
    project_name = "" if project is None else _project_display_name(project)
    project_widget.update(project_name or "No configuration")
    self._refresh_status_progress()
    try:
        summary_widget = self.query_one("#status-summary", _CompatStatic)
    except (NoMatches, WrongType):
        return
    summary_widget.update(self._status_text())


def _set_active_action(self: _ActionsHost, action_id: str | None) -> None:
    self._active_job_action_id = action_id


def set_status(self: _ActionsHost, message: str, level: str = "info") -> None:
    """Record the transient status message and repaint the status bar.

    The message stays until it is replaced; warnings and errors are never
    auto-hidden. Live progress takes the segment while a job runs, and the
    stored message returns when the job finishes.
    """
    self._status_message = sanitize_terminal_label(message)
    self._status_message_level = level if level in _STATUS_LEVELS else "info"
    self._refresh_shell_state()


def _render_status_message(self: _ActionsHost) -> None:
    if not tuple(self.children):
        return
    try:
        message_widget = self.query_one("#status-message", _CompatStatic)
        progress_widget = self.query_one("#status-progress", _CompatStatic)
    except (NoMatches, WrongType):
        return
    level = self._status_message_level
    for candidate in _STATUS_LEVELS:
        message_widget.set_class(candidate == level, f"status-{candidate}")
    message = self._status_message
    show_message = bool(message) and not self._busy
    message_widget.display = show_message
    # Live progress owns the segment while a job runs. It stays mounted but
    # empty when idle, so the project summary keeps its right-aligned slot.
    progress_widget.display = True
    if not show_message:
        message_widget.update("")
        return
    style = _STATUS_LEVEL_STYLES[level]
    prefix = _STATUS_LEVEL_PREFIXES[level]
    text = Text()
    text.append(prefix, style=f"bold {style}")
    text.append(message, style=style)
    message_widget.update(text)


def _clear_output_widget(self: _ActionsHost, output_widget: _WidgetHandle) -> None:
    output_widget.clear()
    plain_text_parts = getattr(output_widget, "_plain_text_parts", None)
    if isinstance(plain_text_parts, list):
        plain_text_parts.clear()


def _append_output_line_to_widget(
    self: _ActionsHost, output_widget: _WidgetHandle, line_text: str, *, previous_line: str | None
) -> str:
    # The pane is a human sink even though the stored session output is a data
    # record. Only the rendered copy is sanitized, so a control character in a
    # project name cannot move the cursor while the run history stays intact.
    display_text = sanitize_terminal_text(line_text, keep_tabs=True)
    rendered = f"{display_text}\n"
    if hasattr(output_widget, "append_plain_text"):
        output_widget.append_plain_text(rendered)
    if _output_line_needs_gap(display_text) and previous_line not in (None, ""):
        output_widget.write("", scroll_end=False)
    output_widget.write(_render_output_line(display_text), scroll_end=False)
    return line_text


def _trim_session_output_lines(self: _ActionsHost) -> int:
    """Drop the oldest batch of lines and report how many were dropped."""
    retained_lines = self._session_output_lines
    retention = self._output_retention_lines()
    overflow = len(retained_lines) - retention
    if overflow <= 0:
        return 0
    # Rebuilding the widget is the expensive half of trimming, so wait for a
    # batch of overflow (roughly half the retention window) before trimming.
    # The trim then drops exactly the overflow, so the pane never holds fewer
    # lines than the retention it advertises.
    batch = max(retention // 2, 1)
    if overflow < batch:
        return 0
    del retained_lines[:overflow]
    self._session_output_dropped_line_count = self._session_output_dropped_line_count + overflow
    return overflow


def _rebuild_output_widget(self: _ActionsHost, output_widget: _WidgetHandle) -> None:
    self._clear_output_widget(output_widget)
    previous_line: str | None = None
    for line_text in self._session_output_lines:
        previous_line = self._append_output_line_to_widget(output_widget, line_text, previous_line=previous_line)
    self._last_output_line = previous_line


def _looks_like_section_header(line_text: str) -> bool:
    stripped = line_text.strip()
    if _TARGET_HEADER_RE.match(stripped) or _PHASE_HEADER_RE.match(stripped):
        return True
    return stripped.startswith("--- ")


def _capture_error_modal_output(self: _ActionsHost, text: str) -> str | None:
    """Return a user-facing error message to pop up for the given output chunk.

    The shared analysis pipeline prints ``? Failed to load target:`` immediately
    before the exception text on the next emitted chunk. Detect that marker and
    capture the following chunk so the UI can surface the failure in a popup
    instead of burying it in the Run log.

    Returns the message to show, or ``None`` when the chunk is not the body of a
    pending target-load failure report.
    """
    pending = self._pending_error_target_name
    if pending is not None:
        self._pending_error_target_name = None
        stripped = text.strip()
        if not stripped or _looks_like_section_header(stripped):
            return None
        return f"Target {pending!r} failed to load.\n\n{stripped}"

    for line in text.splitlines():
        header_match = _TARGET_HEADER_RE.match(line.strip())
        if header_match is not None:
            self._last_output_target_name = header_match.group("name").strip()
        if line.strip() == _TARGET_LOAD_ERROR_MARKER:
            self._pending_error_target_name = self._last_output_target_name
    return None


def _show_error_modal(self: _ActionsHost, title: str, message: str) -> None:
    if self._error_modal_active:
        # One modal is enough to report the failure; stacking a second makes the
        # first one impossible to dismiss without closing both.
        return
    self._error_modal_active = True
    self.push_screen(
        _ErrorScreen(
            title=sanitize_terminal_text(title),
            message=sanitize_terminal_text(message, keep_newlines=True),
        ),
        self._on_error_modal_closed,
    )


def _on_error_modal_closed(self: _ActionsHost, _result: None = None) -> None:
    self._error_modal_active = False


def _report_error(self: _ActionsHost, title: str, message: str) -> None:
    self._write_output(message)
    self._show_error_modal(title, message)


def _write_output(self: _ActionsHost, text: str) -> None:
    output_widget = self.query_one("#output", _SessionOutputLog)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized:
        return

    follow_output = bool(getattr(output_widget, "is_vertical_scroll_end", True))
    scroll_y = None if follow_output else getattr(output_widget, "scroll_y", None)
    line_texts = [chunk[:-1] if chunk.endswith("\n") else chunk for chunk in normalized.splitlines(keepends=True)]
    error_message = self._capture_error_modal_output(normalized)
    self._session_output_lines.extend(line_texts)
    dropped_lines = self._trim_session_output_lines()
    if dropped_lines:
        self._rebuild_output_widget(output_widget)
        # A rebuild replaces every line, so restore the reader's place in the
        # log. The lines that just left the top shift every remaining offset
        # up by their count, so the reader stays on the same text.
        if isinstance(scroll_y, (int, float)):
            with suppress(AttributeError, TypeError):
                output_widget.scroll_to(y=max(0, scroll_y - dropped_lines), animate=False)
    else:
        previous_line = self._last_output_line
        for line_text in line_texts:
            previous_line = self._append_output_line_to_widget(output_widget, line_text, previous_line=previous_line)
        self._last_output_line = previous_line
    if follow_output:
        output_widget.scroll_end(animate=False)
    if error_message is not None:
        self._show_error_modal("Failed to load target", error_message)


def _call_on_ui[ReturnT](self: _ActionsHost, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None:
    """Marshal a worker callback onto the UI thread, or drop it after the exit.

    The analysis runs on a daemon thread that the app does not join, so a quit
    can land while the worker is still unwinding. Once the event loop is gone
    ``call_from_thread`` either raises or never runs the callback; in both cases
    the worker must keep going instead of blocking the process teardown.
    """
    if self._quitting:
        return
    try:
        self.call_from_thread(callback, *args, **kwargs)
    except (_FutureCancelledError, RuntimeError, AttributeError):
        # The loop stopped between the check above and the marshal, or the
        # callback itself failed. Either way the worker must not block teardown;
        # keep the failure visible in the log instead of dropping it silently.
        _LOGGER.debug("Dropped a UI callback from a worker thread", exc_info=True)


def _emit_output_from_thread(self: _ActionsHost, text: str) -> None:
    self._call_on_ui(self._write_output, text.rstrip("\n"))


def _clear_session_output(self: _ActionsHost) -> None:
    output_widget = self.query_one("#output", _SessionOutputLog)

    self._clear_output_widget(output_widget)
    self._session_output_lines.clear()
    self._session_output_dropped_line_count = 0
    self._last_output_line = None
    # Target-load error detection carries state between output chunks; clear it
    # so a marker from one project's output cannot decorate another's.
    self._pending_error_target_name = None
    self._last_output_target_name = None
    self._analyze_help_entry_id = None
    _query_required(self, "#output-title", _CompatStatic).update(self._output_title_text())


def _clear_output_and_refocus(self: _ActionsHost) -> None:
    self._clear_session_output()
    try:
        selection_list: SelectionList[str] = self.query_one(
            f"#{_ANALYZER_LIST_ID_PREFIX}analyzers", _SELECTION_LIST_TYPE
        )
        selection_list.focus()
    except (NoMatches, WrongType):
        self.set_focus(None)


def _toggle_run_log(self: _ActionsHost) -> None:
    """Collapse or restore the run-log pane and give the Analyze browser the width."""
    self._show_run_log = not self._show_run_log
    self._refresh_view()
    self._refresh_shell_state()
    label = "Run log shown." if self._show_run_log else "Run log hidden."
    self.set_status(label, "info")


def _finish_action(
    self: _ActionsHost,
    dirty: bool = False,
    *,
    clear_dirty_on_success: bool = False,
    failed: bool = False,
    run_id: int | None = None,
) -> None:
    if run_id is not None and run_id != self._action_run_id:
        return
    # Read the outcome before the reset clears it: a cancellation request and
    # the job label belong to the action that just ended.
    was_cancelled = self._cancel_requested
    label = (self._active_job_label or "Action").strip()
    finished_action_id = self._active_job_action_id
    started_at = self._active_job_started_at
    elapsed = 0.0 if started_at is None else max(0.0, time.monotonic() - started_at)
    self._busy = False
    self._active_cancellation = None
    self._cancel_requested = False
    self._active_job_label = None
    self._active_job_started_at = None
    self._reset_analysis_progress()
    if clear_dirty_on_success:
        self._dirty = False
    else:
        self._dirty = self._dirty or dirty
    self._set_active_action(None)
    self._refresh_summary()
    self._refresh_shell_state()
    self._refresh_view()
    # Success messages are set by the action itself. Cancellation and failure
    # are only known here, so leave a persistent outcome in the status bar.
    if failed:
        self.set_status(f"{label} failed after {_format_duration_seconds(elapsed)}.", "error")
    elif was_cancelled:
        self.set_status(f"{label} cancelled after {_format_duration_seconds(elapsed)}.", "info")
    if finished_action_id == "action-refresh-ast" and not failed and not was_cancelled:
        self._schedule_project_prewarm()


def _interaction_screen_active(self: _ActionsHost) -> bool:
    return self._active_request is not None


def _handle_toolbar_action(self: _ActionsHost, button_id: str) -> None:
    if self._interaction_screen_active():
        return
    # Quit and Cancel stay available while an action runs: quitting cancels a
    # cancellable run and leaves immediately, and Cancel is the point of the
    # control while the analyzer loop is busy.
    if button_id == "action-quit":
        self._request_quit_shell()
        return
    # View switching and Help only read stored state, so they stay available
    # while a job runs. Mutating actions below remain gated by the busy flag.
    view_name = self._VIEW_ACTIONS.get(button_id)
    if view_name is not None:
        self._activate_view(view_name)
        return
    if button_id == "action-help":
        self._open_help_popup()
        return
    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return
    if button_id == "menu-file-open-project":
        self._open_project_browser()
    elif button_id == "menu-file-new-project":
        self._new_project()


def action_show_analyze(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-analyze")


def action_show_setup(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-setup")


def action_show_settings(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-settings")


def action_show_results(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-results")


def action_show_output(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-output")


def action_show_help(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-help")


def action_toggle_results_empty(self: _ActionsHost) -> None:
    self._toggle_results_show_empty_analyzers()


def action_copy_output(self: _ActionsHost) -> None:
    try:
        output_widget = self.query_one("#output", _SessionOutputLog)
    except (NoMatches, WrongType):
        return

    selected_text = output_widget.selected_text
    text_to_copy = selected_text or output_widget.text
    if not text_to_copy:
        self.set_status("Nothing is available in the Run log yet.", "info")
        return

    self.copy_to_clipboard(text_to_copy)
    if selected_text:
        self.set_status(f"Copied {len(selected_text)} character(s) from the Run log.", "success")
    else:
        self.set_status("Copied all Run log because no text was selected.", "success")


def action_quit_shell(self: _ActionsHost) -> None:
    self._handle_toolbar_action("action-quit")


def action_quit(self: _ActionsHost) -> None:
    """Override Textual's default Ctrl+Q action so quitting cancels first."""
    self._request_quit_shell()


def action_cancel_run(self: _ActionsHost) -> None:
    self._request_cancel_active_action()


def _request_cancel_active_action(self: _ActionsHost) -> None:
    """Stop the running analysis without waiting for the current analyzer."""
    if self._quitting:
        return
    cancellation = self._active_cancellation
    if cancellation is None:
        # Esc is global; keep it silent when there is nothing to stop.
        return
    if self._cancel_requested:
        return
    self._cancel_requested = True
    cancellation.cancel()
    self._write_output("Cancelling the run. Analyzer workers are being stopped.")
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()


def action_save_config(self: _ActionsHost) -> None:
    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return
    if self._active_view == "settings":
        try:
            config_module.save_app_settings(config_module.get_config_path(), self._app_only_cfg)
        except ValueError as exc:
            self._app_settings_unsaved = True
            self._report_error("Save failed", f"Save failed: {exc}")
            return
        self._app_settings_unsaved = False
        self.set_status("App settings saved to your user config.", "success")
        return
    if self._project_path is not None:
        if self._persist_project():
            self.set_status("Configuration saved.", "success")
        return
    raw_path = self._config_path
    if raw_path is None:
        return
    try:
        self._save_config_fn(raw_path, self._cfg)
    except ValueError as exc:
        self._report_error("Save failed", f"Save failed: {exc}")
        return
    self._dirty = False
    self.set_status("Configuration saved.", "success")


def action_back(self: _ActionsHost) -> None:
    if self._interaction_screen_active():
        return
    if self._active_view != "analyze":
        self._activate_view("analyze")


def _request_quit_shell(self: _ActionsHost) -> None:
    """Leave immediately, stopping a cancellable run first.

    The analysis runs in a daemon thread, so the app does not wait for it to
    return. A forced cancel kills the child process group before ``exit`` so no
    analyzer outlives the shell.
    """
    self._quitting = True
    self._prewarm_coordinator.close()
    cancellation = self._active_cancellation
    if cancellation is not None:
        cancellation.cancel(force=True)
    self._set_active_action("action-quit")
    self.exit()


def action_focus_next_control(self: _ActionsHost) -> None:
    self.screen.focus_next()


def action_focus_previous_control(self: _ActionsHost) -> None:
    self.screen.focus_previous()


def _start_action_thread(
    self: _ActionsHost, work: Callable[[], None], *, label: str, action_id: str
) -> threading.Thread:
    """Run an action on a daemon thread the app never joins.

    Textual's thread workers live in the event loop's default executor, which
    ``asyncio.run`` waits for on shutdown. A daemon thread lets Quit return at
    once even when the action is still unwinding; ``_call_on_ui`` keeps the
    worker from touching a UI that is already gone.
    """
    thread = threading.Thread(target=work, name=f"textual-action-{action_id}", daemon=True)
    thread.start()
    return thread


def _start_action(
    self: _ActionsHost,
    label: str,
    action_fn: Callable[..., None],
    *,
    action_id: str,
    marks_dirty: bool = False,
    clear_dirty_on_success: bool = False,
    cancellable: bool = False,
) -> None:
    # Cancel any background prewarm before starting a user-initiated action.
    # Prewarm never holds _busy, so this is separate from the busy guard below.
    # The user action proceeds immediately; the prewarm unwinds on its own.
    if action_id != "action-prewarm" and self._prewarm_coordinator.is_running:
        self._prewarm_coordinator.cancel_active(wait=False)

    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return

    self._action_run_id += 1
    run_id = self._action_run_id
    cancellation = AnalysisCancellation() if cancellable else None
    self._busy = True
    self._active_cancellation = cancellation
    self._cancel_requested = False
    self._active_job_label = label
    self._active_job_started_at = time.monotonic()
    self._reset_analysis_progress()
    self._set_active_action(action_id)
    self._refresh_summary()
    self._refresh_shell_state()
    self._refresh_view()
    self._write_output(f"Starting {label}... Live output is shown in the Run log.")

    def _run() -> None:
        output_stream = _TextualOutput(emit_text_fn=self._emit_output_from_thread)
        dirty = False
        clear_dirty = False
        failed = False
        try:
            with redirect_stdout(output_stream), redirect_stderr(output_stream):
                with self._prewarm_coordinator.cache_writer():
                    result = action_fn(cancellation) if cancellable else action_fn()
                dirty = marks_dirty and bool(result)
                clear_dirty = clear_dirty_on_success
        except self._quit_app_error:
            self._call_on_ui(self.exit)
            return
        except KeyboardInterrupt:
            self._emit_output_from_thread(f"{label} interrupted.")
        except Exception as exc:  # pragma: no cover - runtime-only fallback  # noqa: BLE001
            failed = True
            self._call_on_ui(self._report_error, f"{label} failed", f"{label} failed: {exc}")
        finally:
            self._call_on_ui(
                self._finish_action,
                dirty,
                clear_dirty_on_success=clear_dirty,
                failed=failed,
                run_id=run_id,
            )

    self._start_action_thread(_run, label=label, action_id=action_id)


def _show_setup_no_project(self: _ActionsHost) -> None:
    lv = _query_required(self, "#setup-target-listview", ListView)
    self._setup_target_names_list = []
    lv.clear()
    lv.append(ListItem(_CompatStatic(NO_PROJECT_NOTICE)))
    for label_id in (
        "setup-label-program-dir",
        "setup-label-abb-dir",
        "setup-label-other-dirs",
        "setup-label-icf-dir",
        "setup-label-mode",
    ):
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{label_id}", _CompatStatic).update("")
    for capacity_key in STRING_CAPACITY_KEYS:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#setup-label-capacity-{capacity_key}", _CompatStatic).update("")


def _show_results_no_project(self: _ActionsHost) -> None:
    lv = _query_required(self, "#results-runs-list", ListView)
    self._show_results_no_project_state()
    self._results_run_summaries = []
    self._selected_run_record = None
    self._selected_results_module = None
    self._results_tree_run_id = None
    self._results_tree_render_key = None
    self._results_acknowledged = frozenset()
    self._results_navigation = None
    tree = self._results_tree_widget
    if tree is not None:
        tree.reset(NO_PROJECT_NOTICE, data=None)
    findings_report = self._results_findings_widget
    if findings_report is not None:
        findings_report.update(NO_PROJECT_NOTICE)
    lv.clear()
    lv.append(ListItem(_CompatStatic(NO_PROJECT_NOTICE)))


def _refresh_view(self: _ActionsHost) -> None:  # noqa: PLR0915
    if not tuple(self.children):
        return
    workspace_host = _query_required(self, "#workspace-host", Vertical)
    view_host = _query_required(self, "#view-host", Vertical)
    output_pane = _query_required(self, "#output-pane", Vertical)
    title_widget = _query_required(self, "#view-title", _CompatStatic)
    description_widget = _query_required(self, "#view-description", _CompatStatic)
    note_widget = _query_required(self, "#view-note", _CompatStatic)
    analyze_actions_primary = _query_required(self, "#analyze-actions-primary", Horizontal)
    analyze_browser = _query_required(self, "#analyze-browser", Vertical)
    analyze_split_body = _query_required(self, "#analyze-split-body", Horizontal)
    setup_browser = _query_required(self, "#setup-browser", Horizontal)
    settings_browser = _query_required(self, "#settings-browser", Horizontal)
    results_browser = _query_required(self, "#results-browser", Horizontal)
    output_browser = _query_required(self, "#output-browser", Horizontal)
    plugins_browser = _query_required(self, "#plugins-browser", Vertical)

    view = self._view_state(self._active_view)
    analyze_view = self._active_view == "analyze"
    setup_view = self._active_view == "setup"
    settings_view = self._active_view == "settings"
    results_view = self._active_view == "results"
    output_view = self._active_view == "output"
    plugins_view = self._active_view == "plugins"

    description_widget.set_class(setup_view or results_view or output_view or plugins_view, "is-hidden")
    note_widget.set_class(setup_view or results_view or output_view or plugins_view, "is-hidden")
    view_host.set_class(settings_view or results_view or output_view or plugins_view, "no-view-box")
    title_widget.update(view.title)
    description_widget.update(view.description)
    if analyze_view:
        note_widget.update(self._analyze_note_text())
    elif setup_view:
        note_widget.update(self._setup_note_text())
    elif settings_view:
        note_widget.update(self._settings_note_text())
    else:
        note_widget.update(view.note)
    workspace_host.set_class(analyze_view, "analyze-split")
    workspace_host.set_class(setup_view or settings_view or results_view or output_view or plugins_view, "no-output")
    setup_browser.set_class(self._dirty, "config-mode")
    view_host.set_class(setup_view, "is-hidden")
    output_pane.set_class(
        setup_view or settings_view or results_view or output_view or plugins_view or not self._show_run_log,
        "is-hidden",
    )
    analyze_actions_primary.set_class(not analyze_view, "is-hidden")
    analyze_browser.set_class(not analyze_view, "is-hidden")
    analyze_split_body.set_class(not analyze_view, "is-hidden")
    setup_browser.set_class(not setup_view, "is-hidden")
    settings_browser.set_class(not settings_view, "is-hidden")
    results_browser.set_class(not results_view, "is-hidden")
    output_browser.set_class(not output_view, "is-hidden")
    plugins_browser.set_class(not plugins_view, "is-hidden")
    try:
        analyze_list_actions = self.query_one("#analyze-list-actions", Horizontal)
        analyze_list_actions.set_class(not analyze_view or not self._project_loaded(), "is-hidden")
    except (NoMatches, WrongType):
        pass

    for tab in self.query(".nav-tab"):
        tab_id = tab.id or ""
        tab_view = tab_id.removeprefix("nav-tab-")
        tab.set_class(tab_view == self._active_view, "nav-tab-active")

    # A short trailing marker keeps the running analysis discoverable from any
    # view without widening the tab enough to reflow the bar.
    with suppress(NoMatches, WrongType):
        analyze_tab = self.query_one("#nav-tab-analyze", _CompatStatic)
        analyze_tab.update("Analyze *" if self._busy else "Analyze")
        analyze_tab.set_class(self._busy, "nav-tab-running")

    no_project = not self._project_loaded()
    if no_project:
        self._project_load_warnings = ()
        self._project_scan_warnings = ()
        self._project_scan_errors = ()
        self._limit_notices = ()
        self._migration_required = False

    if analyze_view:
        self._refresh_analyze_target_warning()
        self._refresh_analyze_list()

    if setup_view:
        if no_project:
            self._show_setup_no_project()
        else:
            self._refresh_setup_target_list()
            self._refresh_setup_settings_labels()
            self._ensure_string_capacity_editor()
            self._ensure_analysis_settings_editor()
            self._ensure_layout_settings_editor()
            self._ensure_input_limits_editor()
        # Every control in this view belongs to a project. With no project the
        # whole settings column and the target actions are hidden together,
        # instead of leaving blank project fields and a missing capacity card.
        with suppress(NoMatches, WrongType):
            self.query_one("#setup-settings-section", Vertical).set_class(no_project, "is-hidden")
            self.query_one("#setup-targets-actions", Horizontal).set_class(no_project, "is-hidden")

    if settings_view:
        self._ensure_ceiling_editor()
        self._refresh_settings_labels()
    if plugins_view:
        self._plugins_refresh_view()

    advanced_hidden = not self._show_advanced
    advanced_groups = (
        "setup-group-layout",
        "setup-group-limits",
        "settings-group-ceilings",
    )
    for group_id in advanced_groups:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{group_id}", Vertical).set_class(advanced_hidden, "is-hidden")
    toggle_label = "Hide advanced" if self._show_advanced else "Show advanced"
    for button_id in ("setup-toggle-advanced", "settings-toggle-advanced"):
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{button_id}", Button).label = toggle_label

    if results_view:
        if no_project:
            self._show_results_no_project()
        else:
            self._refresh_results_view()

    if output_view:
        self._refresh_change_review_label()


def _project_loaded(self: _ActionsHost) -> bool:
    return self._project is not None


def _focus_setup_start_control(self: _ActionsHost) -> None:
    """Put focus on the first setup action after a new configuration."""
    with suppress(NoMatches, WrongType):
        self.query_one("#setup-target-browse", Button).focus()


def _managed_projects_dir_or_report(self: _ActionsHost) -> Path | None:
    """Resolve the managed configuration folder, reporting a filesystem failure.

    The folder lives under the user configuration directory and is created on
    demand. An unwritable or unreadable configuration root must not raise out
    of a toolbar action, so the failure is reported through the same popup a
    failed project load uses.
    """
    try:
        return config_module.get_projects_dir()
    except OSError as exc:
        self._report_error(
            "Configuration folder unavailable",
            f"Could not open the configuration folder: {exc}",
        )
        return None


def _has_saved_configurations() -> bool:
    """Whether the configuration folder holds at least one saved configuration."""
    try:
        projects_dir = config_module.get_projects_dir()
        return bool(_saved_configuration_paths(projects_dir))
    except OSError as exc:
        _LOGGER.warning("Could not read the configuration folder: %s", exc)
        return False


def _interaction_locked(self: _ActionsHost) -> bool:
    return not self._project_loaded()


def _refresh_project_scan(self: _ActionsHost) -> None:
    """Refresh the target scan and limit notices used by the warnings views."""
    scan = scan_project_targets(self._cfg)
    self._project_scan_warnings = tuple(scan.warnings)
    self._project_scan_errors = tuple(scan.errors)
    self._limit_notices = tuple(limit_override_notices(self._cfg))


def _toggle_advanced(self: _ActionsHost) -> None:
    """Show or hide the advanced settings rows in both settings views."""
    self._show_advanced = not self._show_advanced
    label = "shown" if self._show_advanced else "hidden"
    self._refresh_view()
    self._refresh_shell_state()
    self.set_status(f"Advanced settings are {label}.", "info")


def _load_project_object(
    self: _ActionsHost,
    project: SattLintProjectFile,
    *,
    prompt_migration: bool = True,
) -> None:
    version = int(project.data.get("slproj_version", _SLPROJ_VERSION))
    if version < _SLPROJ_VERSION and prompt_migration:

        def _apply_migration(response: _InteractionResponse) -> None:
            if not bool(response):
                self._migration_required = True
                self._apply_loaded_project(project)
                self._write_output("Configuration uses an older file version. Migrate it before saving changes.")
                return
            try:
                migration = _migrate_project(project.path)
            except (OSError, ValueError) as exc:
                self._report_error("Migration failed", f"Failed to migrate configuration: {exc}")
                return
            backup = f" Backup: {migration.backup_path}." if migration.backup_path else ""
            self._load_project_object(_load_project_fn(project.path), prompt_migration=False)
            self.set_status(f"Migrated configuration to file version {_SLPROJ_VERSION}.{backup}", "success")

        self.present_request(
            InteractionRequest(
                kind="confirm",
                title="Migrate configuration",
                message=f"{project.path.name} uses an older file version. Migrate it now?",
                note="A version 1 backup is written beside the configuration before it is upgraded.",
            ),
            on_response_fn=_apply_migration,
        )
        return
    self._migration_required = version < _SLPROJ_VERSION
    self._apply_loaded_project(project)


def _advance_project_generation(self: _ActionsHost) -> int:
    """Publish a new project generation token and invalidate stale prewarm."""
    self._project_generation = self._prewarm_coordinator.advance_generation()
    return self._project_generation


def _apply_loaded_project(self: _ActionsHost, project: SattLintProjectFile) -> None:
    previous_project_path = self._project_path
    project_changed = previous_project_path != project.path
    self._advance_project_generation()
    self._project = project
    self._edited_analysis_keys = set()
    self._cfg = project.to_default_merged_config_dict(self._app_only_cfg)
    self._project_path = project.path
    # Artifacts and stored runs from one configuration must not be presented as
    # belonging to another, so the session's last review result and selected run
    # are dropped on a project swap.
    if project_changed:
        self._last_review_outcome = None
        self._selected_run_record = None
        self._results_run_summaries = []
        self._analysis_duration_model = None
    self._project_load_warnings = tuple(project.warnings)
    self._project_scan_warnings = ()
    self._project_scan_errors = ()
    self._limit_notices = ()
    self._dirty = False
    self._startup_output = ""
    self._seed_analyze_selection(project.analyzers)
    # Reopening the same configuration keeps the Run log; only Clear log
    # removes its text. A different configuration starts with a clean log.
    if project_changed:
        self._clear_session_output()
    self._invalidate_results_run_cache()
    if tuple(self.children):
        for warning in project.warnings:
            self._write_output(f"Warning: {warning}")
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()
    self._schedule_project_metadata()
    self._schedule_project_prewarm()
    self.call_after_refresh(self._focus_startup_control)


def _schedule_project_metadata(self: _ActionsHost) -> None:
    """Scan targets, load run-history estimates, and probe cache diagnostics off-thread."""
    if not self._project_loaded():
        return
    token = self._prewarm_coordinator.token
    cfg = deepcopy(self._cfg)
    project_path = self._project_path
    selected_keys = tuple(self._selected_analyzer_keys())
    debug = debug_enabled(cfg)

    def _work() -> None:
        scan = scan_project_targets(cfg)
        warnings = tuple(scan.warnings)
        errors = tuple(scan.errors)
        notices = tuple(limit_override_notices(cfg))
        duration_model = _load_analysis_duration_model(
            "" if project_path is None else str(project_path),
            selected_keys,
        )
        diagnostics_line = startup_cache_diagnostics(cfg).format_line() if debug else None
        self._call_on_ui(
            self._apply_project_metadata,
            token,
            warnings,
            errors,
            notices,
            duration_model,
            diagnostics_line,
        )

    self._start_action_thread(_work, label="Scan project", action_id="project-metadata")


def _apply_project_metadata(
    self: _ActionsHost,
    token: ProjectGenerationToken,
    warnings: tuple[str, ...],
    errors: tuple[str, ...],
    limit_notices: tuple[str, ...],
    duration_model: _DurationModel | None,
    diagnostics_line: str | None,
) -> None:
    if not self._prewarm_coordinator.is_current(token):
        return
    self._project_scan_warnings = warnings
    self._project_scan_errors = errors
    self._limit_notices = limit_notices
    self._analysis_duration_model = duration_model
    if tuple(self.children):
        if diagnostics_line is not None:
            self._write_output(diagnostics_line)
        for warning in warnings:
            self._write_output(f"Warning: {warning}")
        for error in errors:
            self._write_output(f"Error: {error}")
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()


def _schedule_project_prewarm(self: _ActionsHost) -> None:
    """Probe the report cache off the UI thread and prewarm only when stale."""
    probe_fn = self._probe_report_cache_fn
    prewarm_fn = self._prewarm_report_cache_fn
    if probe_fn is None or prewarm_fn is None:
        return
    if not self._project_loaded() or not self._setup_has_targets() or self._plugins_restart_required:
        return
    if debug_enabled(self._cfg):
        return
    selected_keys = tuple(self._selected_analyzer_keys())
    if not selected_keys:
        return
    cfg = deepcopy(self._cfg)
    project_path = self._project_path
    token = self._prewarm_coordinator.token

    def _probe() -> None:
        try:
            with self._prewarm_coordinator.cache_writer():
                if not self._prewarm_coordinator.is_current(token):
                    return
                needs_prewarm = bool(probe_fn(cfg, selected_keys))
        except Exception:
            _LOGGER.debug("Analysis report cache probe failed", exc_info=True)
            return
        if not needs_prewarm or not self._prewarm_coordinator.is_current(token):
            return
        self._call_on_ui(self._start_project_prewarm_action, project_path, cfg, selected_keys, token)

    self._start_action_thread(_probe, label="Probe analysis cache", action_id="action-prewarm-probe")


def _invoke_prewarm(
    prewarm_fn: Callable[..., bool],
    cfg: ConfigDict,
    selected_keys: tuple[str, ...],
    *,
    emit_output_fn: Callable[[str], None],
    cancellation: AnalysisCancellation,
) -> bool:
    if "cancellation" in inspect.signature(prewarm_fn).parameters:
        return bool(
            prewarm_fn(
                cfg,
                selected_keys,
                emit_output_fn=emit_output_fn,
                cancellation=cancellation,
            )
        )
    return bool(prewarm_fn(cfg, selected_keys, emit_output_fn=emit_output_fn))


def _start_project_prewarm_action(
    self: _ActionsHost,
    project_path: Path | None,
    cfg: ConfigDict,
    selected_keys: tuple[str, ...],
    token: ProjectGenerationToken | None = None,
) -> None:
    """Start a background prewarm without blocking the UI.

    Prewarm runs on a daemon thread coordinated by ``PrewarmCoordinator``
    rather than through ``_start_action``: it never sets ``_busy``, so the
    user can edit analyzers, targets, and settings while it runs. A
    configuration save advances the generation token, which cancels the
    stale prewarm and schedules a fresh probe. When the user starts an
    analysis run, ``_start_action`` cancels the prewarm first and locks the
    app as usual. Output is silent unless the prewarm reports issues.
    """
    prewarm_fn = self._prewarm_report_cache_fn
    expected_token = self._prewarm_coordinator.token if token is None else token
    if (
        prewarm_fn is None
        or self._project_path != project_path
        or not self._project_loaded()
        or not self._prewarm_coordinator.is_current(expected_token)
    ):
        return

    def _run_prewarm() -> None:
        active_cancellation = AnalysisCancellation()
        if not self._prewarm_coordinator.begin_job(expected_token, active_cancellation):
            return
        try:
            with self._prewarm_coordinator.cache_writer():
                if active_cancellation.cancelled or not self._prewarm_coordinator.is_current(expected_token):
                    return
                ok = _invoke_prewarm(
                    prewarm_fn,
                    cfg,
                    selected_keys,
                    emit_output_fn=_discard_output,
                    cancellation=active_cancellation,
                )
            if active_cancellation.cancelled or not self._prewarm_coordinator.is_current(expected_token):
                return
            if not ok:
                self._call_on_ui(
                    self.set_status,
                    "Analysis cache prewarm reported issues. You can continue; reports rebuild on demand.",
                    "warning",
                )
        except Exception as exc:  # pragma: no cover - runtime-only fallback  # noqa: BLE001
            if not active_cancellation.cancelled:
                self._call_on_ui(
                    self.set_status,
                    f"Analysis cache prewarm failed: {exc}. Reports rebuild on demand.",
                    "warning",
                )
        finally:
            self._prewarm_coordinator.finish_job(active_cancellation)

    self._start_action_thread(_run_prewarm, label="Prewarm analysis cache", action_id="action-prewarm")


def _refresh_ast_cache_action(self: _ActionsHost) -> None:
    """Explicitly load every target through the parser AST cache."""
    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return
    if not self._project_loaded():
        self.set_status("Open a configuration before refreshing the parser AST cache.", "warning")
        return
    if not self._setup_has_targets():
        self.set_status("No configured analysis targets are available for the cache refresh.", "warning")
        return
    refresh_fn = self._refresh_ast_cache_fn
    if refresh_fn is None:
        self._write_output("Parser AST cache refresh is unavailable in this session.")
        return
    cfg = deepcopy(self._cfg)

    def _run_refresh() -> None:
        ok = refresh_fn(cfg, emit_output_fn=self._emit_output_from_thread)
        if ok:
            self._call_on_ui(self.set_status, "Parser AST cache refreshed.", "success")
        else:
            self._call_on_ui(
                self.set_status,
                "Parser AST cache refresh reported issues. You can continue; stale entries will rebuild on demand.",
                "warning",
            )

    self._start_action("Refresh parser AST cache", _run_refresh, action_id="action-refresh-ast")


def _load_configuration_path(self: _ActionsHost, path: Path) -> bool:
    try:
        project = _load_project_fn(path)
    except (ValueError, OSError) as exc:
        self._report_error("Failed to load configuration", f"Failed to load configuration: {exc}")
        return False
    self._load_project_object(project)
    self.set_status(f"Opened configuration: {path.name}", "success")
    return True


def _auto_open_only_configuration(self: _ActionsHost) -> bool:
    """Open the sole saved configuration at startup, if there is exactly one."""
    if self._project is not None:
        return False
    try:
        projects_dir = config_module.get_projects_dir()
    except OSError as exc:
        _LOGGER.warning("Could not read the configuration folder: %s", exc)
        return False
    saved = _saved_configuration_paths(projects_dir)
    if len(saved) != 1:
        return False
    try:
        project = _load_project_fn(saved[0])
    except (ValueError, OSError) as exc:
        _LOGGER.warning("Could not open the only saved configuration: %s", exc)
        return False
    self._load_project_object(project)
    self.set_status(f"Opened configuration: {saved[0].name}", "success")
    return True


def _open_project_browser(self: _ActionsHost, *, auto_open_single: bool = True) -> None:
    managed_projects_dir = _managed_projects_dir_or_report(self)
    if managed_projects_dir is None:
        return
    projects_dir = managed_projects_dir
    if not projects_dir.is_dir():
        projects_dir = Path.cwd().resolve()

    if auto_open_single:
        saved = _saved_configuration_paths(projects_dir)
        if len(saved) == 1:
            self._load_configuration_path(saved[0])
            return

    def _on_project_result(result: Path | tuple[str, Path] | None) -> None:
        if isinstance(result, Path):
            self._load_configuration_path(result)
            return
        if _is_delete_request(result):
            self._confirm_delete_configuration(result[1])

    self.push_screen(_ProjectPickerScreen(projects_dir=projects_dir), _on_project_result)


def _confirm_delete_configuration(self: _ActionsHost, path: Path) -> None:
    def _do_delete(response: _InteractionResponse) -> None:
        if not bool(response):
            self.set_status("Delete canceled.", "info")
            return
        try:
            path.unlink()
        except OSError as exc:
            self._report_error("Failed to delete configuration", f"Failed to delete configuration: {exc}")
            return
        project = self._project
        if project is not None and project.path == path:
            self._advance_project_generation()
            self._project = None
            self._project_path = None
            self._refresh_analysis_duration_model()
            self._cfg = self._app_only_cfg.copy()
            self._dirty = False
            self._last_review_outcome = None
            self._selected_run_record = None
            self._results_run_summaries = []
            self._analyze_selected_entry_ids.clear()
            self._clear_session_output()
            self._refresh_summary()
            self._refresh_view()
            self._refresh_shell_state()
        self.set_status(f"Deleted configuration: {path.name}", "success")
        self._open_project_browser(auto_open_single=False)

    self.present_request(
        InteractionRequest(
            kind="confirm",
            title="Delete configuration",
            message=f"Delete {path.name}? This cannot be undone.",
            note="The configuration file will be permanently removed.",
        ),
        on_response_fn=_do_delete,
    )


_INVALID_CONFIGURATION_NAME_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_CONFIGURATION_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{index}" for index in range(1, 10)),
        *(f"lpt{index}" for index in range(1, 10)),
    }
)


def _new_configuration_name(raw: str) -> str | None:
    """Return a usable configuration name, or ``None`` for an invalid entry."""
    candidate = raw.strip()
    if candidate.casefold().endswith(_SLPROJ_SUFFIX):
        candidate = candidate[: -len(_SLPROJ_SUFFIX)].rstrip()
    if not candidate or candidate.startswith(".") or candidate.endswith("."):
        return None
    if any(char in _INVALID_CONFIGURATION_NAME_CHARS or ord(char) < 32 for char in candidate):
        return None
    if candidate.split(".", 1)[0].casefold() in _WINDOWS_RESERVED_CONFIGURATION_NAMES:
        return None
    return candidate


def _new_project(self: _ActionsHost) -> None:
    if self._active_request is not None:
        return
    projects_dir = _managed_projects_dir_or_report(self)
    if projects_dir is None:
        return
    request = InteractionRequest(
        kind="prompt",
        title="New Configuration",
        message="Enter a name for the new configuration.",
        note=f"Saved in {projects_dir}",
    )

    def _apply_response(response: _InteractionResponse) -> None:
        name = _new_configuration_name(str(response or ""))
        if name is None:
            self.set_status(
                "Configuration name is invalid. Use a name without a path, extension, or reserved characters.",
                "warning",
            )
            return
        project_path = (projects_dir / f"{name}{_SLPROJ_SUFFIX}").resolve()
        if project_path.exists():
            self.set_status(f"A configuration named {name} already exists.", "warning")
            return
        try:
            project = _init_project(project_path)
        except (FileExistsError, OSError, ValueError) as exc:
            self._report_error("Failed to create configuration", f"Failed to create configuration: {exc}")
            return
        self._load_project_object(project)
        self._activate_view("setup")
        self.call_after_refresh(self._focus_setup_start_control)
        self.set_status(f"Created configuration: {project_path}", "success")

    self.present_request(request, on_response_fn=_apply_response)


def _is_delete_request(value: object) -> TypeGuard[tuple[str, Path]]:
    """Whether a project-picker result asks to delete the named configuration."""
    if not is_object_sequence(value) or len(value) != 2:
        return False
    return value[0] == "delete" and isinstance(value[1], Path)


def _json_value_copy(value: object) -> JsonValue:
    """Copy a configuration value into the JSON shape a project file holds."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if is_object_list(value):
        return [_json_value_copy(item) for item in value]
    if is_object_mapping(value):
        return {str(key): _json_value_copy(item) for key, item in value.items()}
    raise ValueError(f"{type(value).__name__} is not a value a project file can hold.")


def _json_object_copy(value: object) -> JsonObject:
    """The ``[analysis]`` table as a JSON object, or an empty one when unset."""
    if not is_object_mapping(value):
        return {}
    return {str(key): _json_value_copy(item) for key, item in value.items()}


def _string_list_config_value(cfg_raw: Mapping[str, object], key: str) -> list[str]:
    """One configured string list, or an empty list when the key is missing.

    Every entry is written as text: a project file holds string lists, and the
    UI cfg may carry ``Path`` values for the configured directory lists.
    """
    value = cfg_raw.get(key)
    if not is_object_list(value):
        return []
    return [str(item) for item in value]


def _config_mode(cfg_raw: Mapping[str, object]) -> ConfigMode:
    """The analysis mode to write.

    A project file only accepts ``official`` or ``draft`` and ``save_project``
    does not validate, so any other value is written as the ``official``
    default instead of leaving a file the next load would refuse.
    """
    raw_mode = str(cfg_raw.get("mode", "official")).strip().casefold()
    return "draft" if raw_mode == "draft" else "official"


def _project_capacity_table(project: SattLintProjectFile) -> StringCapacitiesDict:
    """The project file's capacity table."""
    return project.data["string_capacities"]


def _project_string_capacities(cfg_raw: Mapping[str, object], project: SattLintProjectFile) -> StringCapacitiesDict:
    """The capacities to write, falling back to the project file and standards.

    A UI-only cfg built from a bare dictionary may not carry the table yet, but
    the loaded project still does. Validating the resolved table is what keeps a
    missing or non-positive value out of the saved file.
    """
    table = cfg_raw.get("string_capacities")
    if not is_object_mapping(table):
        table = _project_capacity_table(project)
    return validate_string_capacities(table, location="the configuration").as_dict()


def _persist_project(self: _ActionsHost, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool:
    """Save the in-memory configuration to its project file.

    Returns whether the configuration is now on disk. A missing project has
    nothing to save, so it reports failure and the caller keeps the shell in the
    unsaved state. ``report_errors=False`` keeps a routine auto-save quiet
    instead of opening an error dialog on every change. A successful save
    advances the generation token, cancelling stale prewarm work, and schedules
    a fresh report-cache probe unless the caller is doing plugin cleanup that
    requires a restart first.
    """
    project = self._project
    if project is None:
        return False
    if self._migration_required:
        if report_errors:
            self._report_error(
                "Configuration needs migration",
                "This configuration uses an older file version. Migrate it before saving changes.",
            )
        return False
    cfg_raw: Mapping[str, object] = self._cfg
    try:
        capacities = _project_string_capacities(cfg_raw, project)
    except ValueError as exc:
        if report_errors:
            self._report_error("Failed to save configuration", f"Failed to save configuration: {exc}")
        return False

    program_dir = str(cfg_raw.get("program_dir", ""))
    abb_lib_dir = str(cfg_raw.get("ABB_lib_dir", ""))
    icf_dir = str(cfg_raw.get("icf_dir", ""))
    other_lib_dirs = _string_list_config_value(cfg_raw, "other_lib_dirs")
    # A project owns only the analysis keys it declares plus keys the user
    # explicitly edits here. Everything else is inherited from the user
    # configuration and must keep inheriting it.
    owned_keys: set[str] = set(project.data["analysis"])
    owned_keys.update(self._edited_analysis_keys)
    # Ceilings belong to the user configuration. The merged runtime table carries
    # them so the loader can clamp, but writing them here would bake one user's
    # bound into the configuration file.
    analysis_settings = {
        key: value
        for key, value in _json_object_copy(cfg_raw.get("analysis")).items()
        if key in owned_keys and key not in BYTE_LIMIT_CEILINGS
    }
    try:
        project_data: ProjectDict = {
            "slproj_version": _SLPROJ_VERSION,
            "analyzed_programs_and_libraries": _string_list_config_value(cfg_raw, "analyzed_programs_and_libraries"),
            "analyzers": list(project.analyzers),
            "string_capacities": capacities,
            "mode": _config_mode(cfg_raw),
            "program_dir": program_dir,
            "ABB_lib_dir": abb_lib_dir,
            "icf_dir": icf_dir,
            "other_lib_dirs": other_lib_dirs,
            "analysis": analysis_settings,
        }
        _save_slproj(project.path, project_data)
    except (ValueError, OSError) as exc:
        if report_errors:
            self._report_error("Failed to save configuration", f"Failed to save configuration: {exc}")
        return False
    self._dirty = False
    self._advance_project_generation()
    if schedule_prewarm:
        self._schedule_project_prewarm()
    return True


def _refresh_shell_state(self: _ActionsHost) -> None:  # noqa: PLR0915
    if not tuple(self.children):
        return
    output_title_widget = _query_required(self, "#output-title", _CompatStatic)
    output_widget = self.query_one("#output", _SessionOutputLog)
    interaction_host = _query_required(self, "#interaction-host", Vertical)
    analyze_run_selected_button = _query_required(self, "#analyze-run-selected", Button)
    analyze_cancel_run_button = _query_required(self, "#analyze-cancel-run", Button)
    analyze_select_all_button = _query_required(self, "#analyze-select-all", Button)
    output_generate_change_review_button = _query_required(self, "#output-generate-change-review", Button)
    analyze_clear_selection_button = _query_required(self, "#analyze-clear-selection", Button)
    analyze_clear_output_button = _query_required(self, "#analyze-clear-output", Button)
    analyze_toggle_output_button = _query_required(self, "#analyze-toggle-output", Button)

    self._sync_output_title_spinner()
    output_title_widget.update(self._output_title_text())
    interaction_active = self._active_request is not None
    output_widget.set_class(interaction_active, "interaction-active")
    interaction_host.set_class(self._interaction_pane is not None, "active")
    toolbar_disabled = self._busy or interaction_active
    with suppress(NoMatches, WrongType):
        self.query_one("#menu-file-open-project", Button).disabled = toolbar_disabled or not _has_saved_configurations()
    analyze_view = self._active_view == "analyze"
    setup_view = self._active_view == "setup"
    settings_view = self._active_view == "settings"
    results_view = self._active_view == "results"
    output_view = self._active_view == "output"
    plugins_view = self._active_view == "plugins"
    interaction_locked = self._interaction_locked()
    selected_keys = self._selected_analyzer_keys()

    analyze_run_selected_button.disabled = (
        toolbar_disabled
        or not analyze_view
        or interaction_locked
        or not self._setup_has_targets()
        or not selected_keys
        or self._plugins_restart_required
        or self._plugins_operation_running
    )
    cancellable_active = self._busy and self._active_cancellation is not None
    analyze_cancel_run_button.disabled = not cancellable_active or self._cancel_requested or not analyze_view
    analyze_select_all_button.disabled = (
        toolbar_disabled or not analyze_view or interaction_locked or not bool(self._analyzer_entry_ids())
    )
    output_generate_change_review_button.disabled = (
        toolbar_disabled
        or not output_view
        or interaction_locked
        or not self._setup_has_targets()
        or self._plugins_operation_running
    )
    analyze_clear_selection_button.disabled = (
        toolbar_disabled or not analyze_view or interaction_locked or not bool(self._analyze_selected_entry_ids)
    )
    analyze_toggle_output_button.disabled = toolbar_disabled or not analyze_view
    analyze_toggle_output_button.label = "Hide log" if self._show_run_log else "Show log"
    analyze_clear_output_button.disabled = toolbar_disabled or not analyze_view or not self._show_run_log
    results_expand_button = _query_required(self, "#results-expand-all", Button)
    results_collapse_button = _query_required(self, "#results-collapse-all", Button)
    # Browsing stored history is safe while a run is active: the run list, the
    # tree controls, and the findings pane only read saved data. Deleting a run
    # still waits because the run history is mutating state.
    results_browse_disabled = interaction_active or interaction_locked or not results_view
    results_expand_button.disabled = results_browse_disabled
    results_collapse_button.disabled = results_browse_disabled
    try:
        results_delete_run_button = self.query_one("#results-delete-run", Button)
        results_delete_run_button.disabled = results_browse_disabled or self._busy or self._selected_run_record is None
    except (NoMatches, WrongType):
        pass
    try:
        results_runs_list = self.query_one("#results-runs-list", ListView)
        results_runs_list.disabled = results_browse_disabled
    except (NoMatches, WrongType):
        pass
    for selection_list in self.query(_SELECTION_LIST_TYPE):
        widget_id = selection_list.id or ""
        if widget_id.startswith(_ANALYZER_LIST_ID_PREFIX):
            selection_list.disabled = toolbar_disabled or not analyze_view or interaction_locked

    for btn_id in (
        "setup-edit-program-dir",
        "setup-edit-abb-dir",
        "setup-edit-other-lib-dirs",
        "setup-edit-icf-dir",
        "setup-toggle-mode",
        "setup-target-browse",
        "setup-refresh-ast-cache",
    ):
        _query_required(self, f"#{btn_id}", Button).disabled = toolbar_disabled or not setup_view or interaction_locked
    _query_required(self, "#setup-edit-other-lib-dirs-remove", Button).disabled = (
        toolbar_disabled
        or not setup_view
        or interaction_locked
        or not bool(_stringify_list_values(self._cfg.get("other_lib_dirs")))
    )
    _query_required(self, "#setup-target-remove", Button).disabled = (
        toolbar_disabled
        or not setup_view
        or interaction_locked
        or not bool(self._configured_target_names())
        or self._selected_configured_target is None
    )
    for btn_id in (
        "settings-toggle-run-history",
        "settings-edit-run-history-limit",
        "settings-toggle-debug",
        "settings-toggle-updates",
        "settings-check-updates",
        "settings-edit-output-retention",
    ):
        _query_required(self, f"#{btn_id}", Button).disabled = toolbar_disabled or not settings_view
    # The analysis, layout, unsafe-token, and ceiling editors are built after
    # the shell composes, so they are matched by id prefix instead of a fixed
    # list. They all mutate the configuration or the app settings.
    for button in self.query(Button):
        button_id = button.id or ""
        if button_id == _TOKENS_BUTTON_ID or button_id.startswith(_ANALYSIS_BUTTON_PREFIX):
            button.disabled = toolbar_disabled or not setup_view or interaction_locked
        elif button_id.startswith(_CEILING_BUTTON_PREFIX):
            button.disabled = toolbar_disabled or not settings_view
    for capacity_key in STRING_CAPACITY_KEYS:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#setup-edit-capacity-{capacity_key}", Button).disabled = (
                toolbar_disabled or not setup_view or interaction_locked
            )
    for limit_key in _INPUT_LIMIT_KEYS:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#setup-edit-limit-{limit_key}", Button).disabled = (
                toolbar_disabled or not setup_view or interaction_locked
            )
    if setup_view and self._project_loaded():
        self._refresh_setup_settings_labels()
        self._refresh_input_limit_labels()
    if settings_view:
        self._refresh_settings_labels()
    if plugins_view:
        self._plugins_refresh_buttons()
    self._render_status_message()


def on_click(self: _ActionsHost, event: Click) -> None:
    _on_nav_tab_click(self, event)


def _on_nav_tab_click(self: _ActionsHost, event: Click) -> None:
    if self._interaction_screen_active():
        return
    widget = event.widget
    if widget is None:
        return
    widget_id = widget.id or ""
    if widget_id.startswith("nav-tab-"):
        view_name = widget_id.removeprefix("nav-tab-")
        self._activate_view(view_name)


def on_button_pressed(self: _ActionsHost, event: Button.Pressed) -> None:
    button_id = event.button.id or ""
    if self._handle_input_limit_button(button_id):
        return
    if self._handle_string_capacity_button(button_id):
        return
    if self._handle_analysis_setting_button(button_id):
        return
    button_actions: dict[str, Callable[[], None]] = {
        "setup-toggle-advanced": self._toggle_advanced,
        "settings-toggle-advanced": self._toggle_advanced,
        "setup-target-remove": lambda: self._remove_selected_setup_target(self._selected_configured_target),
        "setup-target-browse": self._open_file_browser,
        "analyze-run-selected": self._run_selected_analyzers,
        "analyze-cancel-run": self._request_cancel_active_action,
        "analyze-select-all": self._select_all_analyzers,
        "analyze-clear-selection": self._clear_selected_analyzers,
        "analyze-toggle-output": self._toggle_run_log,
        "analyze-clear-output": self._clear_output_and_refocus,
        "results-expand-all": self._expand_all_results,
        "results-collapse-all": self._collapse_all_results,
        "results-delete-run": self._delete_selected_run,
        "output-generate-change-review": self._run_generate_change_review,
        "plugins-install": self._plugins_install_action,
        "plugins-disable": self._plugins_disable_action,
        "plugins-remove": self._plugins_remove_action,
        "setup-edit-program-dir": lambda: self._open_dir_picker("program_dir", label="program_dir"),
        "setup-edit-abb-dir": lambda: self._open_dir_picker("ABB_lib_dir", label="ABB_lib_dir"),
        "setup-edit-other-lib-dirs": lambda: self._open_dir_picker(
            "other_lib_dirs", label="other_lib_dirs", is_list=True
        ),
        "setup-edit-other-lib-dirs-remove": self._remove_other_lib_dir,
        "setup-toggle-mode": self._toggle_setup_mode,
        "setup-refresh-ast-cache": self._refresh_ast_cache_action,
        "setup-edit-icf-dir": lambda: self._open_dir_picker("icf_dir", label="icf_dir"),
        "settings-toggle-run-history": lambda: self._toggle_app_section_flag(
            "run_history", "enabled", label="run history"
        ),
        "settings-edit-run-history-limit": lambda: self._queue_app_int_prompt(
            "run_history", "limit", label="keep last N runs"
        ),
        "settings-toggle-debug": self._toggle_app_debug,
        "settings-toggle-updates": self._toggle_update_checks,
        "settings-check-updates": self._check_for_updates_now,
        "settings-edit-output-retention": lambda: self._queue_app_int_prompt(
            "output", "retention_lines", label="run log retention"
        ),
        "menu-help": self._open_help_popup,
    }
    action = button_actions.get(button_id)
    if action is not None:
        action()
        return
    self._handle_toolbar_action(button_id)


if TYPE_CHECKING:

    class _TextualActionsMixin:
        def present_request(
            self, request: InteractionRequest, on_response_fn: Callable[[_InteractionResponse], None] | None = None
        ) -> None: ...
        async def present_request_async(self, request: InteractionRequest) -> _InteractionResponse: ...
        def _schedule_ui_coroutine(
            self,
            coroutine_factory: Callable[[], Coroutine[object, object, None]],
            *,
            fallback_fn: Callable[[], None] | None = None,
        ) -> None: ...
        def _complete_request(self, request: InteractionRequest, response: _InteractionResponse) -> None: ...
        def _resolve_request(self, request: InteractionRequest, response: _InteractionResponse) -> None: ...
        def _refresh_summary(self) -> None: ...
        def _set_active_action(self, action_id: str | None) -> None: ...
        def set_status(self, message: str, level: str = "info") -> None: ...
        def _render_status_message(self) -> None: ...
        def _clear_output_widget(self, output_widget: _WidgetHandle) -> None: ...
        def _append_output_line_to_widget(
            self, output_widget: _WidgetHandle, line_text: str, *, previous_line: str | None
        ) -> str: ...
        def _trim_session_output_lines(self) -> int: ...
        def _rebuild_output_widget(self, output_widget: _WidgetHandle) -> None: ...
        def _capture_error_modal_output(self, text: str) -> str | None: ...
        def _show_error_modal(self, title: str, message: str) -> None: ...
        def _on_error_modal_closed(self, _result: None = None) -> None: ...
        def _report_error(self, title: str, message: str) -> None: ...
        def _write_output(self, text: str) -> None: ...
        def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None: ...
        def _emit_output_from_thread(self, text: str) -> None: ...
        def _clear_session_output(self) -> None: ...
        def _clear_output_and_refocus(self) -> None: ...
        def _toggle_run_log(self) -> None: ...
        def _finish_action(
            self,
            dirty: bool = False,
            *,
            clear_dirty_on_success: bool = False,
            failed: bool = False,
            run_id: int | None = None,
        ) -> None: ...
        def _interaction_screen_active(self) -> bool: ...
        def _handle_toolbar_action(self, button_id: str) -> None: ...
        def on_click(self, event: Click) -> None: ...
        def _project_loaded(self) -> bool: ...
        def _focus_setup_start_control(self) -> None: ...
        def _interaction_locked(self) -> bool: ...
        def _load_project_object(self, project: SattLintProjectFile) -> None: ...
        def _refresh_ast_cache_action(self) -> None: ...
        def _open_project_browser(self, *, auto_open_single: bool = True) -> None: ...
        def _load_configuration_path(self, path: Path) -> bool: ...
        def _auto_open_only_configuration(self) -> bool: ...
        def _confirm_delete_configuration(self, path: Path) -> None: ...
        def _new_project(self) -> None: ...
        def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
        def _show_setup_no_project(self) -> None: ...
        def _show_results_no_project(self) -> None: ...
        def action_show_analyze(self) -> None: ...
        def action_show_setup(self) -> None: ...
        def action_show_settings(self) -> None: ...
        def action_show_results(self) -> None: ...
        def action_show_output(self) -> None: ...
        def action_show_help(self) -> None: ...
        def action_toggle_results_empty(self) -> None: ...
        def action_copy_output(self) -> None: ...
        def action_quit_shell(self) -> None: ...
        def action_quit(self) -> None: ...
        def action_cancel_run(self) -> None: ...
        def action_save_config(self) -> None: ...
        def action_back(self) -> None: ...
        def _request_quit_shell(self) -> None: ...
        def _request_cancel_active_action(self) -> None: ...
        def action_focus_next_control(self) -> None: ...
        def action_focus_previous_control(self) -> None: ...
        def _start_action_thread(self, work: Callable[[], None], *, label: str, action_id: str) -> threading.Thread: ...
        def _start_action(
            self,
            label: str,
            action_fn: Callable[..., None],
            *,
            action_id: str,
            marks_dirty: bool = False,
            clear_dirty_on_success: bool = False,
            cancellable: bool = False,
        ) -> None: ...
        def _refresh_view(self) -> None: ...
        def _refresh_shell_state(self) -> None: ...
        def on_button_pressed(self, event: Button.Pressed) -> None: ...
else:

    class _TextualActionsMixin:
        """Binds shared action helpers and event handlers onto the main Textual shell."""

        present_request = present_request
        present_request_async = present_request_async
        _schedule_ui_coroutine = _schedule_ui_coroutine
        _complete_request = _complete_request
        _resolve_request = _resolve_request
        _refresh_summary = _refresh_summary
        _set_active_action = _set_active_action
        set_status = set_status
        _render_status_message = _render_status_message
        _clear_output_widget = _clear_output_widget
        _append_output_line_to_widget = _append_output_line_to_widget
        _trim_session_output_lines = _trim_session_output_lines
        _rebuild_output_widget = _rebuild_output_widget
        _capture_error_modal_output = _capture_error_modal_output
        _show_error_modal = _show_error_modal
        _on_error_modal_closed = _on_error_modal_closed
        _report_error = _report_error
        _write_output = _write_output
        _call_on_ui = _call_on_ui
        _emit_output_from_thread = _emit_output_from_thread
        _clear_session_output = _clear_session_output
        _clear_output_and_refocus = _clear_output_and_refocus
        _toggle_run_log = _toggle_run_log
        _finish_action = _finish_action
        _interaction_screen_active = _interaction_screen_active
        _handle_toolbar_action = _handle_toolbar_action
        on_click = on_click
        _project_loaded = _project_loaded
        _focus_setup_start_control = _focus_setup_start_control
        _interaction_locked = _interaction_locked
        _refresh_project_scan = _refresh_project_scan
        _toggle_advanced = _toggle_advanced
        _load_project_object = _load_project_object
        _apply_loaded_project = _apply_loaded_project
        _advance_project_generation = _advance_project_generation
        _schedule_project_metadata = _schedule_project_metadata
        _apply_project_metadata = _apply_project_metadata
        _schedule_project_prewarm = _schedule_project_prewarm
        _start_project_prewarm_action = _start_project_prewarm_action
        _refresh_ast_cache_action = _refresh_ast_cache_action
        _open_project_browser = _open_project_browser
        _load_configuration_path = _load_configuration_path
        _auto_open_only_configuration = _auto_open_only_configuration
        _confirm_delete_configuration = _confirm_delete_configuration
        _new_project = _new_project
        _persist_project = _persist_project
        _show_setup_no_project = _show_setup_no_project
        _show_results_no_project = _show_results_no_project
        action_show_analyze = action_show_analyze
        action_show_setup = action_show_setup
        action_show_settings = action_show_settings
        action_show_results = action_show_results
        action_show_output = action_show_output
        action_show_help = action_show_help
        action_toggle_results_empty = action_toggle_results_empty
        action_copy_output = action_copy_output
        action_quit_shell = action_quit_shell
        action_quit = action_quit
        action_cancel_run = action_cancel_run
        action_save_config = action_save_config
        action_back = action_back
        _request_quit_shell = _request_quit_shell
        _request_cancel_active_action = _request_cancel_active_action
        action_focus_next_control = action_focus_next_control
        action_focus_previous_control = action_focus_previous_control
        _start_action_thread = _start_action_thread
        _start_action = _start_action
        _refresh_view = _refresh_view
        _refresh_shell_state = _refresh_shell_state
        on_button_pressed = on_button_pressed
