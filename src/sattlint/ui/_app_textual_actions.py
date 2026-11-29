from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from concurrent.futures import CancelledError as _FutureCancelledError
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

try:
    from rich.rule import Rule as _RichRule  # type: ignore[import-untyped]
    from rich.text import Text as _RichText  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional dependency path
    _RichRule = None
    _RichText = None

from .. import config as config_module
from ..application.cancellation import AnalysisCancellation
from ..config.string_capacities import (
    STRING_CAPACITY_KEYS,
    StringCapacitiesDict,
    standard_string_capacities_dict,
    validate_string_capacities,
)
from ..project import load_project as _load_project_fn
from ..project.io import (
    SLPROJ_FILENAME as _SLPROJ_FILENAME,
)
from ..project.io import (
    SLPROJ_VERSION as _SLPROJ_VERSION,
)
from ..project.io import (
    init_project as _init_project,
)
from ..project.io import (
    save_project as _save_slproj,
)
from ..project.types import ProjectDict
from ..utils.casefolding import casefold_key
from ..utils.terminal_text import sanitize_terminal_text
from ._app_textual_shared import (
    _ANALYZER_LIST_ID_PREFIX,
    _TEXTUAL_BUTTON,
    _TEXTUAL_HORIZONTAL,
    _TEXTUAL_LIST_ITEM,
    _TEXTUAL_LIST_VIEW,
    _TEXTUAL_QUERY_ERRORS,
    _TEXTUAL_SELECTION_LIST,
    _TEXTUAL_STATIC,
    _TEXTUAL_VERTICAL,
    NO_PROJECT_NOTICE,
    InteractionRequest,
    _query_required,
    _stringify_list_values,
    _TextualOutput,
)
from ._app_textual_widgets import (
    _AstRefreshModalScreen,
    _ErrorScreen,
    _InteractionPane,
    _ProjectPickerScreen,
)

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
_SESSION_OUTPUT_MAX_LINES = 4000


def _styled_output_text(*segments: tuple[str, str]) -> object:
    if _RichText is None:
        return "".join(text for text, _style in segments)
    text = _RichText()
    for segment, style in segments:
        text.append(segment, style=style)
    return text


def _label_value_renderable(label: str, value: str, *, value_style: str = _OUTPUT_ACCENT) -> object:
    return _styled_output_text((f"{label}: ", f"bold {_OUTPUT_MUTED}"), (value, value_style))


def _render_output_line(line_text: str) -> object:
    stripped = line_text.strip()
    if not stripped:
        return ""

    target_match = _TARGET_HEADER_RE.match(stripped)
    if target_match is not None:
        target_name = target_match.group("name")
        if _RichRule is None:
            return f"Target: {target_name}"
        return _RichRule(
            cast(
                Any, _styled_output_text(("Library ", f"bold {_OUTPUT_MUTED}"), (target_name, f"bold {_OUTPUT_ACCENT}"))
            ),
            style=_OUTPUT_RULE,
        )

    phase_match = _PHASE_HEADER_RE.match(stripped)
    if phase_match is not None:
        if _RichRule is None:
            return stripped
        return _RichRule(
            cast(
                Any,
                _styled_output_text(
                    (
                        f"[{phase_match.group('index')}/{phase_match.group('total')}] ",
                        f"bold {_OUTPUT_MUTED}",
                    ),
                    (phase_match.group("label"), f"bold {_OUTPUT_ACCENT}"),
                ),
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


def _pending_interaction_queue(self: Any) -> deque[tuple[InteractionRequest, Any | None]]:
    """Requests raised while another interaction owns the screen.

    Completing a queued request with ``None`` made an unseen confirmation look
    like a denial, so requests wait here and are presented in arrival order.
    """
    pending = getattr(self, "_pending_interactions", None)
    if pending is None:
        pending = deque()
        self._pending_interactions = pending
    return pending


def present_request(self: Any, request: InteractionRequest, on_response_fn: Any | None = None) -> None:
    if self._active_request is not None:
        _pending_interaction_queue(self).append((request, on_response_fn))
        return

    interaction_host = _query_required(self, "#interaction-host", _TEXTUAL_VERTICAL)

    def _resolve_response(response: object) -> None:
        self._resolve_request(request, response)

    pane = _InteractionPane(request, submit_response_fn=_resolve_response)
    previous_focus = getattr(self, "focused", None)
    # Mount before recording the request: a mount that raises must not leave
    # the shell locked behind a request that never reached the screen.
    interaction_host.mount(pane)
    self._active_request = request
    self._active_request_callback = on_response_fn
    self._interaction_pane = pane
    self._interaction_previous_focus = previous_focus
    self._refresh_shell_state()


async def present_request_async(self: Any, request: InteractionRequest) -> object:
    self.present_request(request)
    return await asyncio.wrap_future(request.result_future)


def _track_ui_task(self: Any, task: asyncio.Task[object]) -> None:
    pending_ui_tasks = getattr(self, "_pending_ui_tasks", None)
    if pending_ui_tasks is None:
        pending_ui_tasks = set()
        self._pending_ui_tasks = pending_ui_tasks
    pending_ui_tasks.add(task)

    def _on_task_done(done_task: asyncio.Task[object]) -> None:
        pending_ui_tasks.discard(done_task)
        if done_task.cancelled():
            return
        exception = done_task.exception()
        if exception is not None:
            # The coroutine runs on the UI loop, so report here rather than
            # dropping the failure with the task.
            self._report_error("Action failed", f"Action failed: {exception}")

    task.add_done_callback(_on_task_done)


def _schedule_ui_coroutine(self: Any, coroutine_factory: Any, *, fallback_fn: Any | None = None) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        if fallback_fn is not None:
            fallback_fn()
        return
    task = loop.create_task(coroutine_factory())
    _track_ui_task(self, task)


def _complete_request(self: Any, request: InteractionRequest, response: object) -> None:
    request.response = response
    if not request.result_future.done():
        request.result_future.set_result(response)


def _resolve_request(self: Any, request: InteractionRequest, response: object) -> None:
    if request is not self._active_request:
        return

    pane = self._interaction_pane
    request_callback = self._active_request_callback
    previous_focus = getattr(self, "_interaction_previous_focus", None)
    self._active_request = None
    self._active_request_callback = None
    self._interaction_pane = None
    self._interaction_previous_focus = None
    if pane is not None:
        pane.remove()
    self._refresh_shell_state()
    self._complete_request(request, response)
    if request_callback is not None and not request.cancelled:
        request_callback(response)
    pending = _pending_interaction_queue(self)
    if pending:
        next_request, next_callback = pending.popleft()
        self.present_request(next_request, next_callback)
    elif (
        self._active_request is None
        and previous_focus is not None
        and bool(getattr(previous_focus, "is_mounted", True))
    ):
        # Only take focus back when no other request or callback took the
        # screen; restoring it would otherwise steal focus from the new pane.
        self.call_after_refresh(previous_focus.focus)


def _project_display_name(project: object) -> str:
    """The label the status bar shows for the open configuration.

    The project file's stem is a display label for a configuration file, not
    a SattLine name, so it folds as text when checked against the project
    suffix and falls back to the folder that holds the file.
    """
    path = getattr(project, "path", None)
    label = str(getattr(path, "stem", "") or "").strip()
    if label and casefold_key(label) not in {casefold_key(_SLPROJ_FILENAME), ""}:
        return label
    root = getattr(project, "root", None)
    return str(getattr(root, "name", "") or "").strip()


def _refresh_summary(self: Any) -> None:
    if not tuple(getattr(self, "children", ())):
        return
    try:
        project_widget = self.query_one("#status-project", _TEXTUAL_STATIC)
    except _TEXTUAL_QUERY_ERRORS:
        return
    project = getattr(self, "_project", None)
    project_name = "" if project is None else _project_display_name(project)
    project_widget.update(project_name or "No configuration")
    self._refresh_status_progress()
    try:
        summary_widget = self.query_one("#status-summary", _TEXTUAL_STATIC)
    except _TEXTUAL_QUERY_ERRORS:
        return
    summary_widget.update(self._status_text())


def _set_active_action(self: Any, action_id: str | None) -> None:
    self._active_job_action_id = action_id


def _clear_output_widget(self: Any, output_widget: Any) -> None:
    output_widget.clear()
    plain_text_parts = getattr(output_widget, "_plain_text_parts", None)
    if isinstance(plain_text_parts, list):
        plain_text_parts.clear()


def _append_output_line_to_widget(self: Any, output_widget: Any, line_text: str, *, previous_line: str | None) -> str:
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


def _trim_session_output_lines(self: Any) -> int:
    """Drop the oldest batch of lines and report how many were dropped."""
    retained_lines = getattr(self, "_session_output_lines", None)
    if not isinstance(retained_lines, list):
        return 0
    retention = getattr(self, "_output_retention_lines", lambda: _SESSION_OUTPUT_MAX_LINES)()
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
    self._session_output_dropped_line_count = int(getattr(self, "_session_output_dropped_line_count", 0)) + overflow
    return overflow


def _rebuild_output_widget(self: Any, output_widget: Any) -> None:
    self._clear_output_widget(output_widget)
    previous_line: str | None = None
    for line_text in getattr(self, "_session_output_lines", []):
        previous_line = self._append_output_line_to_widget(output_widget, line_text, previous_line=previous_line)
    self._last_output_line = previous_line


def _looks_like_section_header(line_text: str) -> bool:
    stripped = line_text.strip()
    if _TARGET_HEADER_RE.match(stripped) or _PHASE_HEADER_RE.match(stripped):
        return True
    return stripped.startswith("--- ")


def _capture_error_modal_output(self: Any, text: str) -> str | None:
    """Return a user-facing error message to pop up for the given output chunk.

    The shared analysis pipeline prints ``? Failed to load target:`` immediately
    before the exception text on the next emitted chunk. Detect that marker and
    capture the following chunk so the UI can surface the failure in a popup
    instead of burying it in the Session output.

    Returns the message to show, or ``None`` when the chunk is not the body of a
    pending target-load failure report.
    """
    pending = getattr(self, "_pending_error_target_name", None)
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
            self._pending_error_target_name = getattr(self, "_last_output_target_name", None)
    return None


def _show_error_modal(self: Any, title: str, message: str) -> None:
    if bool(getattr(self, "_error_modal_active", False)):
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


def _on_error_modal_closed(self: Any, _result: object | None = None) -> None:
    self._error_modal_active = False


def _report_error(self: Any, title: str, message: str) -> None:
    self._write_output(message)
    self._show_error_modal(title, message)


def _write_output(self: Any, text: str) -> None:
    output_widget = self.query_one("#output")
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
        previous_line = getattr(self, "_last_output_line", None)
        for line_text in line_texts:
            previous_line = self._append_output_line_to_widget(output_widget, line_text, previous_line=previous_line)
        self._last_output_line = previous_line
    if follow_output:
        output_widget.scroll_end(animate=False)
    if error_message is not None:
        self._show_error_modal("Failed to load target", error_message)


def _call_on_ui(self: Any, callback: Any, *args: object, **kwargs: object) -> None:
    """Marshal a worker callback onto the UI thread, or drop it after the exit.

    The analysis runs on a daemon thread that the app does not join, so a quit
    can land while the worker is still unwinding. Once the event loop is gone
    ``call_from_thread`` either raises or never runs the callback; in both cases
    the worker must keep going instead of blocking the process teardown.
    """
    if bool(getattr(self, "_quitting", False)):
        return
    try:
        self.call_from_thread(callback, *args, **kwargs)
    except (_FutureCancelledError, RuntimeError, AttributeError):
        # The loop stopped between the check above and the marshal, or the
        # callback itself failed. Either way the worker must not block teardown;
        # keep the failure visible in the log instead of dropping it silently.
        _LOGGER.debug("Dropped a UI callback from a worker thread", exc_info=True)


def _emit_output_from_thread(self: Any, text: str) -> None:
    self._call_on_ui(self._write_output, text.rstrip("\n"))


def _clear_session_output(self: Any) -> None:
    output_widget = _query_required(self, "#output")

    self._clear_output_widget(output_widget)
    self._session_output_lines.clear()
    self._session_output_dropped_line_count = 0
    self._last_output_line = None
    # Target-load error detection carries state between output chunks; clear it
    # so a marker from one project's output cannot decorate another's.
    self._pending_error_target_name = None
    self._last_output_target_name = None
    self._analyze_help_entry_id = None
    self._results_empty_state_written = False
    _query_required(self, "#output-title", _TEXTUAL_STATIC).update(self._output_title_text())


def _clear_output_and_refocus(self: Any) -> None:
    self._clear_session_output()
    try:
        selection_list = self.query_one(f"#{_ANALYZER_LIST_ID_PREFIX}analyzers", _TEXTUAL_SELECTION_LIST)
        selection_list.focus()
    except _TEXTUAL_QUERY_ERRORS:
        self.set_focus(None)


def _finish_action(self: Any, dirty: bool = False, *, clear_dirty_on_success: bool = False) -> None:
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


def _interaction_screen_active(self: Any) -> bool:
    return self._active_request is not None


def _handle_toolbar_action(self: Any, button_id: str) -> None:
    if self._interaction_screen_active():
        return
    # Quit and Cancel stay available while an action runs: quitting cancels a
    # cancellable run and leaves immediately, and Cancel is the point of the
    # control while the analyzer loop is busy.
    if button_id == "action-quit":
        self._request_quit_shell()
        return
    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return
    view_name = self._VIEW_ACTIONS.get(button_id)
    if view_name is not None:
        self._activate_view(view_name)
    elif button_id == "action-help":
        self._open_help_popup()
    elif button_id == "menu-file-open-project":
        self._open_project_browser()
    elif button_id == "menu-file-new-project":
        self._new_project()


def action_show_analyze(self: Any) -> None:
    self._handle_toolbar_action("action-analyze")


def action_show_setup(self: Any) -> None:
    self._handle_toolbar_action("action-setup")


def action_show_settings(self: Any) -> None:
    self._handle_toolbar_action("action-settings")


def action_show_results(self: Any) -> None:
    self._handle_toolbar_action("action-results")


def action_show_output(self: Any) -> None:
    self._handle_toolbar_action("action-output")


def action_show_help(self: Any) -> None:
    self._handle_toolbar_action("action-help")


def action_toggle_results_empty(self: Any) -> None:
    self._toggle_results_show_empty_analyzers()


def action_prompt_view_filter(self: Any) -> None:
    if self._interaction_screen_active():
        return
    if self._busy:
        self._write_output("Wait for the current action to finish before filtering lists.")
        return
    if self._active_view == "analyze":
        self._prompt_analyze_filter()
        return
    if self._active_view == "setup":
        self._prompt_setup_filter()
        return
    self._write_output("Filtering is available only in the Analyze and Setup views.")


def action_copy_output(self: Any) -> None:
    try:
        output_widget = self.query_one("#output")
    except _TEXTUAL_QUERY_ERRORS:
        return

    selected_text = str(getattr(output_widget, "selected_text", "") or "")
    text_to_copy = selected_text or str(getattr(output_widget, "text", "") or "")
    if not text_to_copy:
        self._write_output("Nothing is available in Session output yet.")
        return

    self.copy_to_clipboard(text_to_copy)
    if selected_text:
        self._write_output(f"Copied {len(selected_text)} character(s) from Session output.")
    else:
        self._write_output("Copied all Session output because no text was selected.")


def action_quit_shell(self: Any) -> None:
    self._handle_toolbar_action("action-quit")


def action_quit(self: Any) -> None:
    """Override Textual's default Ctrl+Q action so quitting cancels first."""
    self._request_quit_shell()


def action_cancel_run(self: Any) -> None:
    self._request_cancel_active_action()


def _request_cancel_active_action(self: Any) -> None:
    """Stop the running analysis without waiting for the current analyzer."""
    if bool(getattr(self, "_quitting", False)):
        return
    cancellation = getattr(self, "_active_cancellation", None)
    if cancellation is None:
        # Esc is global; keep it silent when there is nothing to stop.
        return
    if bool(getattr(self, "_cancel_requested", False)):
        return
    self._cancel_requested = True
    cancellation.cancel()
    self._write_output("Cancelling the run. Analyzer workers are being stopped.")
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()


def action_clear_output(self: Any) -> None:
    self._clear_session_output()


def _make_project_relative(path: str, anchor: Path) -> str:
    if not path or not path.strip():
        return ""
    p = Path(path)
    try:
        return p.relative_to(anchor).as_posix()
    except ValueError:
        return p.as_posix()


def _saved_root_is_external(path: str) -> bool:
    """Whether a saved root names a location outside the project directory.

    A rooted or drive-qualified path resolves outside the project even when it
    is not fully absolute. On Windows a path such as ``/some/dir``, or its
    backslash spelling, is rooted but drive-relative: ``is_absolute()`` is
    false, yet joining it onto the project directory keeps the project drive
    and replaces the rest of the path. Recording ``allow_external_roots`` for
    that shape keeps the saved file consistent with the containment check the
    loader applies on the next open.
    """
    if not path:
        return False
    candidate = Path(path)
    return candidate.is_absolute() or bool(candidate.root) or bool(candidate.drive)


def action_save_config(self: Any) -> None:
    if self._active_view == "settings":
        try:
            config_module.save_app_settings(config_module.get_config_path(), self._app_only_cfg)
        except ValueError as exc:
            self._app_settings_unsaved = True
            self._report_error("Save failed", f"Save failed: {exc}")
            return
        self._app_settings_unsaved = False
        self._write_output("App settings saved to your user config.")
        return
    if getattr(self, "_project_path", None) is not None:
        if self._persist_project():
            self._write_output("Configuration saved.")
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
    self._write_output("Configuration saved.")


def action_back(self: Any) -> None:
    if self._interaction_screen_active():
        return
    if self._active_view != "analyze":
        self._activate_view("analyze")


def _request_quit_shell(self: Any) -> None:
    """Leave immediately, stopping a cancellable run first.

    The analysis runs in a daemon thread, so the app does not wait for it to
    return. A forced cancel kills the child process group before ``exit`` so no
    analyzer outlives the shell.
    """
    self._quitting = True
    cancellation = getattr(self, "_active_cancellation", None)
    if cancellation is not None:
        cancellation.cancel(force=True)
    self._set_active_action("action-quit")
    self.exit()


def action_focus_next_control(self: Any) -> None:
    self.focus_next()


def action_focus_previous_control(self: Any) -> None:
    self.focus_previous()


def _start_action_thread(self: Any, work: Any, *, label: str, action_id: str) -> threading.Thread:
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
    self: Any,
    label: str,
    action_fn: Any,
    *,
    action_id: str,
    marks_dirty: bool = False,
    clear_dirty_on_success: bool = False,
    cancellable: bool = False,
) -> None:
    if self._busy:
        self._write_output("Another action is still running. Wait for it to finish first.")
        return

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
    if action_id in ("action-analyze",):
        self._clear_session_output()
    self._write_output(f"Starting {label}... Live output is shown in this panel.")

    def _run() -> None:
        output_stream = _TextualOutput(emit_text_fn=self._emit_output_from_thread)
        dirty = False
        clear_dirty = False
        try:
            with redirect_stdout(output_stream), redirect_stderr(output_stream):
                result = action_fn(cancellation) if cancellable else action_fn()
                dirty = marks_dirty and bool(result)
                clear_dirty = clear_dirty_on_success
        except self._quit_app_error:
            self._call_on_ui(self.exit)
            return
        except KeyboardInterrupt:
            self._emit_output_from_thread(f"{label} interrupted.")
        except Exception as exc:  # pragma: no cover - runtime-only fallback  # noqa: BLE001
            self._call_on_ui(self._report_error, f"{label} failed", f"{label} failed: {exc}")
        finally:
            self._call_on_ui(self._finish_action, dirty, clear_dirty_on_success=clear_dirty)

    self._start_action_thread(_run, label=label, action_id=action_id)


def _show_setup_no_project(self: Any) -> None:
    lv = _query_required(self, "#setup-target-listview", _TEXTUAL_LIST_VIEW)
    self._setup_target_names_list = []
    lv.clear()
    lv.append(_TEXTUAL_LIST_ITEM(_TEXTUAL_STATIC(NO_PROJECT_NOTICE)))
    for label_id in (
        "setup-label-program-dir",
        "setup-label-abb-dir",
        "setup-label-other-dirs",
        "setup-label-icf-dir",
        "setup-label-mode",
    ):
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one(f"#{label_id}", _TEXTUAL_STATIC).update("")
    for capacity_key in STRING_CAPACITY_KEYS:
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one(f"#setup-label-capacity-{capacity_key}", _TEXTUAL_STATIC).update("")


def _show_results_no_project(self: Any) -> None:
    lv = _query_required(self, "#results-runs-list", _TEXTUAL_LIST_VIEW)
    self._results_run_summaries = []
    self._selected_run_record = None
    self._selected_results_module = None
    self._results_tree_run_id = None
    self._results_tree_render_key = None
    tree = getattr(self, "_results_tree_widget", None)
    if tree is not None:
        tree.reset(NO_PROJECT_NOTICE, data=None)
    findings_report = getattr(self, "_results_findings_widget", None)
    if findings_report is not None:
        findings_report.update(NO_PROJECT_NOTICE)
    lv.clear()
    lv.append(_TEXTUAL_LIST_ITEM(_TEXTUAL_STATIC(NO_PROJECT_NOTICE)))


def _refresh_view(self: Any) -> None:  # noqa: PLR0915
    if not tuple(getattr(self, "children", ())):
        return
    workspace_host = _query_required(self, "#workspace-host", _TEXTUAL_VERTICAL)
    view_host = _query_required(self, "#view-host", _TEXTUAL_VERTICAL)
    output_pane = _query_required(self, "#output-pane", _TEXTUAL_VERTICAL)
    title_widget = _query_required(self, "#view-title", _TEXTUAL_STATIC)
    description_widget = _query_required(self, "#view-description", _TEXTUAL_STATIC)
    note_widget = _query_required(self, "#view-note", _TEXTUAL_STATIC)
    analyze_actions_primary = _query_required(self, "#analyze-actions-primary", _TEXTUAL_HORIZONTAL)
    analyze_browser = _query_required(self, "#analyze-browser", _TEXTUAL_VERTICAL)
    analyze_split_body = _query_required(self, "#analyze-split-body", _TEXTUAL_HORIZONTAL)
    setup_browser = _query_required(self, "#setup-browser", _TEXTUAL_HORIZONTAL)
    settings_browser = _query_required(self, "#settings-browser", _TEXTUAL_HORIZONTAL)
    results_browser = _query_required(self, "#results-browser", _TEXTUAL_HORIZONTAL)
    output_browser = _query_required(self, "#output-browser", _TEXTUAL_HORIZONTAL)

    view = self._view_state(self._active_view)
    analyze_view = self._active_view == "analyze"
    setup_view = self._active_view == "setup"
    settings_view = self._active_view == "settings"
    results_view = self._active_view == "results"
    output_view = self._active_view == "output"

    description_widget.set_class(setup_view or results_view or output_view, "is-hidden")
    note_widget.set_class(setup_view or results_view or output_view, "is-hidden")
    view_host.set_class(settings_view or results_view or output_view, "no-view-box")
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
    workspace_host.set_class(setup_view or settings_view or results_view or output_view, "no-output")
    setup_browser.set_class(self._dirty, "config-mode")
    view_host.set_class(setup_view, "is-hidden")
    output_pane.set_class(setup_view or settings_view or results_view or output_view, "is-hidden")
    analyze_actions_primary.set_class(not analyze_view, "is-hidden")
    analyze_browser.set_class(not analyze_view, "is-hidden")
    analyze_split_body.set_class(not analyze_view, "is-hidden")
    setup_browser.set_class(not setup_view, "is-hidden")
    settings_browser.set_class(not settings_view, "is-hidden")
    results_browser.set_class(not results_view, "is-hidden")
    output_browser.set_class(not output_view, "is-hidden")
    try:
        analyze_list_actions = self.query_one("#analyze-list-actions", _TEXTUAL_HORIZONTAL)
        analyze_list_actions.set_class(not analyze_view or not self._project_loaded(), "is-hidden")
    except _TEXTUAL_QUERY_ERRORS:
        pass

    for tab in self.query(".nav-tab"):
        tab_id = str(getattr(tab, "id", "") or "")
        tab_view = tab_id.removeprefix("nav-tab-")
        tab.set_class(tab_view == self._active_view, "nav-tab-active")

    no_project = not self._project_loaded()

    if analyze_view:
        self._refresh_analyze_list()

    if setup_view:
        if no_project:
            self._show_setup_no_project()
        else:
            self._refresh_setup_target_list()
            self._refresh_setup_settings_labels()
            self._ensure_string_capacity_editor()
        # Every control in this view belongs to a project. With no project the
        # whole settings column and the target actions are hidden together,
        # instead of leaving blank project fields and a missing capacity card.
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one("#setup-settings-section", _TEXTUAL_VERTICAL).set_class(no_project, "is-hidden")
            self.query_one("#setup-targets-actions", _TEXTUAL_HORIZONTAL).set_class(no_project, "is-hidden")

    if settings_view:
        self._refresh_settings_labels()

    if results_view:
        if no_project:
            self._show_results_no_project()
        else:
            self._refresh_results_view()


def _project_loaded(self: Any) -> bool:
    return getattr(self, "_project", None) is not None


def _interaction_locked(self: Any) -> bool:
    return not self._project_loaded() or bool(getattr(self, "_ast_refresh_pending", False))


def _load_project_object(self: Any, project: Any) -> None:
    self._project = project
    self._cfg = project.to_default_merged_config_dict(cast(dict[str, object], self._app_only_cfg))
    self._project_path = project.path
    self._dirty = False
    self._startup_output = ""
    self._seed_analyze_selection(project.analyzers)
    self._analyze_filter_text = ""
    self._setup_filter_text = ""
    self._ast_refresh_pending = True
    self._clear_session_output()
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()
    self._start_project_ast_refresh()


def _start_project_ast_refresh(self: Any) -> None:
    ensure_fn = getattr(self, "_ensure_ast_cache_fn", None)
    if not callable(ensure_fn) or not self._setup_has_targets():
        self._finish_project_ast_refresh(None)
        return
    screen = _AstRefreshModalScreen(refresh_fn=lambda emit_status: ensure_fn(self._cfg, emit_output_fn=emit_status))
    self.push_screen(screen, callback=self._finish_project_ast_refresh)


def _finish_project_ast_refresh(self: Any, result: object | None) -> None:
    self._ast_refresh_pending = False
    if result is not None:
        output = str(getattr(result, "output", "") or "").strip("\n")
        if output:
            with suppress(*_TEXTUAL_QUERY_ERRORS):
                self._write_output(output)
        if not bool(getattr(result, "ok", True)):
            with suppress(*_TEXTUAL_QUERY_ERRORS):
                self._write_output(
                    "AST cache refresh reported issues. You can continue; the cache will rebuild on demand."
                )
    self._refresh_summary()
    self._refresh_view()
    self._refresh_shell_state()
    self.call_after_refresh(self._focus_startup_control)


def _open_project_browser(self: Any) -> None:
    projects_dir = config_module.get_projects_dir()
    if not projects_dir.is_dir():
        projects_dir = Path.cwd().resolve()

    def _on_project_result(result: object) -> None:
        if isinstance(result, Path):
            try:
                project = _load_project_fn(result)
            except (ValueError, OSError) as exc:
                self._report_error("Failed to load configuration", f"Failed to load configuration: {exc}")
                return
            self._load_project_object(project)
            self._write_output(f"Opened configuration: {result.name}")
            return
        if isinstance(result, tuple) and result and result[0] == "delete":
            path = result[1]
            if isinstance(path, Path):
                self._confirm_delete_configuration(path)

    self.push_screen(_ProjectPickerScreen(projects_dir=projects_dir), _on_project_result)


def _confirm_delete_configuration(self: Any, path: Path) -> None:
    def _do_delete(response: object) -> None:
        if not bool(response):
            self._write_output("Delete canceled.")
            return
        try:
            path.unlink()
        except OSError as exc:
            self._report_error("Failed to delete configuration", f"Failed to delete configuration: {exc}")
            return
        project = getattr(self, "_project", None)
        if project is not None and getattr(project, "path", None) == path:
            self._project = None
            self._project_path = None
            self._cfg = dict(cast(dict[str, object], getattr(self, "_app_only_cfg", {})))
            self._dirty = False
            self._analyze_selected_entry_ids.clear()
            self._clear_session_output()
            self._refresh_summary()
            self._refresh_view()
            self._refresh_shell_state()
        self._write_output(f"Deleted configuration: {path.name}")
        self._open_project_browser()

    self.present_request(
        InteractionRequest(
            kind="confirm",
            title="Delete configuration",
            message=f"Delete {path.name}? This cannot be undone.",
            note="The configuration file will be permanently removed.",
        ),
        on_response_fn=_do_delete,
    )


def _new_project(self: Any) -> None:
    if self._active_request is not None:
        return
    default_path = Path.cwd() / f"project{_SLPROJ_FILENAME}"
    request = InteractionRequest(
        kind="prompt",
        title="New configuration",
        message="Enter the path for the new configuration.",
        default=str(default_path),
        note="Relative paths resolve from the current directory, not the configuration folder.",
    )

    def _resolve_project_path(raw: str) -> Path:
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = Path.cwd() / target
        if raw.endswith(("/", "\\")) or target.is_dir():
            target = target / f"project{_SLPROJ_FILENAME}"
        elif target.suffix.lower() != _SLPROJ_FILENAME:
            target = target.with_suffix(_SLPROJ_FILENAME)
        return target.resolve()

    def _apply_response(response: object) -> None:
        raw = str(response or "").strip()
        if not raw:
            self._write_output("Configuration path cannot be empty.")
            return
        project_path = _resolve_project_path(raw)
        if project_path.exists():
            self._write_output(f"A configuration already exists at {project_path}.")
            return
        try:
            project = _init_project(project_path)
        except (FileExistsError, OSError, ValueError) as exc:
            self._report_error("Failed to create configuration", f"Failed to create configuration: {exc}")
            return
        self._load_project_object(project)
        self._write_output(f"Created configuration: {project_path}")

    self.present_request(request, on_response_fn=_apply_response)


def _project_string_capacities(cfg_raw: Mapping[str, object], project: object) -> StringCapacitiesDict:
    """The capacities to write, falling back to the project file and standards.

    A UI-only cfg built from a bare dictionary may not carry the table yet, but
    the loaded project still does. Validating the resolved table is what keeps a
    missing or non-positive value out of the saved file.
    """
    table = cfg_raw.get("string_capacities")
    if not isinstance(table, Mapping):
        project_data = getattr(project, "data", None)
        if isinstance(project_data, Mapping):
            table = cast(Mapping[str, object], project_data).get("string_capacities")
    if table is None:
        table = standard_string_capacities_dict()
    return validate_string_capacities(table, location="the configuration").as_dict()


def _persist_project(self: Any) -> bool:
    """Save the in-memory configuration to its project file.

    Returns whether the configuration is now on disk. A missing project has
    nothing to save, so it reports failure and the caller keeps the shell in the
    unsaved state.
    """
    project = getattr(self, "_project", None)
    if project is None:
        return False
    cfg_raw: dict[str, object] = self._cfg
    root = project.root
    try:
        capacities = _project_string_capacities(cfg_raw, project)
    except ValueError as exc:
        self._report_error("Failed to save configuration", f"Failed to save configuration: {exc}")
        return False
    program_dir = _make_project_relative(str(cfg_raw.get("program_dir", "")), root)
    abb_lib_dir = _make_project_relative(str(cfg_raw.get("ABB_lib_dir", "")), root)
    icf_dir = _make_project_relative(str(cfg_raw.get("icf_dir", "")), root)
    other_lib_dirs = [
        _make_project_relative(str(p), root) for p in cast(list[str], cfg_raw.get("other_lib_dirs") or [])
    ]
    saved_roots = (program_dir, abb_lib_dir, icf_dir, *other_lib_dirs)
    external_root = any(_saved_root_is_external(path) for path in saved_roots)
    allow_external_roots = external_root or bool(project.data.get("allow_external_roots", False))
    project_data: ProjectDict = {
        "slproj_version": _SLPROJ_VERSION,
        "analyzed_programs_and_libraries": list(cast(list[str], cfg_raw.get("analyzed_programs_and_libraries") or [])),
        "analyzers": list(getattr(project, "analyzers", ())),
        "string_capacities": capacities,
        "mode": str(cfg_raw.get("mode", "official")),
        "program_dir": program_dir,
        "ABB_lib_dir": abb_lib_dir,
        "icf_dir": icf_dir,
        "other_lib_dirs": other_lib_dirs,
        "allow_external_roots": allow_external_roots,
        "analysis": dict(cast(dict[str, object], cfg_raw.get("analysis") or {})),
    }
    try:
        _save_slproj(project.path, project_data)
    except (ValueError, OSError) as exc:
        self._report_error("Failed to save configuration", f"Failed to save configuration: {exc}")
        return False
    self._dirty = False
    return True


def _refresh_shell_state(self: Any) -> None:  # noqa: PLR0915
    if not tuple(getattr(self, "children", ())):
        return
    output_title_widget = _query_required(self, "#output-title", _TEXTUAL_STATIC)
    output_widget = _query_required(self, "#output")
    interaction_host = _query_required(self, "#interaction-host", _TEXTUAL_VERTICAL)
    analyze_run_selected_button = _query_required(self, "#analyze-run-selected", _TEXTUAL_BUTTON)
    analyze_cancel_run_button = _query_required(self, "#analyze-cancel-run", _TEXTUAL_BUTTON)
    analyze_select_all_button = _query_required(self, "#analyze-select-all", _TEXTUAL_BUTTON)
    output_generate_change_review_button = _query_required(self, "#output-generate-change-review", _TEXTUAL_BUTTON)
    analyze_clear_selection_button = _query_required(self, "#analyze-clear-selection", _TEXTUAL_BUTTON)
    analyze_clear_output_button = _query_required(self, "#analyze-clear-output", _TEXTUAL_BUTTON)

    self._sync_output_title_spinner()
    output_title_widget.update(self._output_title_text())
    interaction_active = self._active_request is not None
    output_widget.set_class(interaction_active, "interaction-active")
    interaction_host.set_class(interaction_active, "active")
    toolbar_disabled = self._busy or interaction_active
    analyze_view = self._active_view == "analyze"
    setup_view = self._active_view == "setup"
    settings_view = self._active_view == "settings"
    results_view = self._active_view == "results"
    output_view = self._active_view == "output"
    interaction_locked = self._interaction_locked()
    selected_keys = self._selected_analyzer_keys()

    analyze_run_selected_button.disabled = (
        toolbar_disabled or not analyze_view or interaction_locked or not self._setup_has_targets() or not selected_keys
    )
    cancellable_active = self._busy and getattr(self, "_active_cancellation", None) is not None
    analyze_cancel_run_button.disabled = (
        not cancellable_active or bool(getattr(self, "_cancel_requested", False)) or not analyze_view
    )
    analyze_select_all_button.disabled = (
        toolbar_disabled or not analyze_view or interaction_locked or not bool(self._analyzer_entry_ids())
    )
    output_generate_change_review_button.disabled = (
        toolbar_disabled or not output_view or interaction_locked or not self._setup_has_targets()
    )
    analyze_clear_selection_button.disabled = (
        toolbar_disabled or not analyze_view or interaction_locked or not bool(self._analyze_selected_entry_ids)
    )
    analyze_clear_output_button.disabled = toolbar_disabled or not analyze_view
    try:
        analyze_clear_filter_button = self.query_one("#analyze-clear-filter", _TEXTUAL_BUTTON)
        analyze_clear_filter_button.disabled = toolbar_disabled or not analyze_view or interaction_locked
    except _TEXTUAL_QUERY_ERRORS:
        pass
    results_expand_button = _query_required(self, "#results-expand-all", _TEXTUAL_BUTTON)
    results_collapse_button = _query_required(self, "#results-collapse-all", _TEXTUAL_BUTTON)
    results_expand_button.disabled = toolbar_disabled or not results_view or interaction_locked
    results_collapse_button.disabled = toolbar_disabled or not results_view or interaction_locked
    try:
        results_delete_run_button = self.query_one("#results-delete-run", _TEXTUAL_BUTTON)
        results_delete_run_button.disabled = (
            toolbar_disabled
            or not results_view
            or interaction_locked
            or getattr(self, "_selected_run_record", None) is None
        )
    except _TEXTUAL_QUERY_ERRORS:
        pass
    try:
        results_runs_list = self.query_one("#results-runs-list", _TEXTUAL_LIST_VIEW)
        results_runs_list.disabled = toolbar_disabled or not results_view or interaction_locked
    except _TEXTUAL_QUERY_ERRORS:
        pass
    for selection_list in self.query(_TEXTUAL_SELECTION_LIST):
        widget_id = str(getattr(selection_list, "id", "") or "")
        if widget_id.startswith(_ANALYZER_LIST_ID_PREFIX):
            selection_list.disabled = toolbar_disabled or not analyze_view or interaction_locked

    for btn_id in (
        "setup-edit-program-dir",
        "setup-edit-abb-dir",
        "setup-edit-other-lib-dirs",
        "setup-edit-icf-dir",
        "setup-toggle-mode",
        "setup-target-browse",
    ):
        _query_required(self, f"#{btn_id}", _TEXTUAL_BUTTON).disabled = (
            toolbar_disabled or not setup_view or interaction_locked
        )
    _query_required(self, "#setup-edit-other-lib-dirs-remove", _TEXTUAL_BUTTON).disabled = (
        toolbar_disabled
        or not setup_view
        or interaction_locked
        or not bool(_stringify_list_values(self._cfg.get("other_lib_dirs")))
    )
    _query_required(self, "#setup-target-remove", _TEXTUAL_BUTTON).disabled = (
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
        "settings-edit-output-retention",
        "settings-edit-review-output-dir",
    ):
        _query_required(self, f"#{btn_id}", _TEXTUAL_BUTTON).disabled = toolbar_disabled or not settings_view
    for capacity_key in STRING_CAPACITY_KEYS:
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one(f"#setup-edit-capacity-{capacity_key}", _TEXTUAL_BUTTON).disabled = (
                toolbar_disabled or not setup_view or interaction_locked
            )
    if setup_view and self._project_loaded():
        self._refresh_setup_settings_labels()
    if settings_view:
        self._refresh_settings_labels()


def on_click(self: Any, event: Any) -> None:
    _on_nav_tab_click(self, event)


def _on_nav_tab_click(self: Any, event: Any) -> None:
    if self._interaction_screen_active():
        return
    if self._busy:
        return
    widget = getattr(event, "widget", None)
    if widget is None:
        return
    widget_id = str(getattr(widget, "id", "") or "")
    if widget_id.startswith("nav-tab-"):
        view_name = widget_id.removeprefix("nav-tab-")
        self._activate_view(view_name)


def on_button_pressed(self: Any, event: Any) -> None:
    button_id = event.button.id or ""
    if self._handle_string_capacity_button(button_id):
        return
    button_actions: dict[str, Any] = {
        "setup-target-remove": lambda: self._remove_selected_setup_target(self._selected_configured_target),
        "setup-target-browse": self._open_file_browser,
        "analyze-run-selected": self._run_selected_analyzers,
        "analyze-cancel-run": self._request_cancel_active_action,
        "analyze-select-all": self._select_all_analyzers,
        "analyze-clear-filter": lambda: self._set_analyze_filter_text(""),
        "analyze-clear-selection": self._clear_selected_analyzers,
        "analyze-clear-output": self._clear_output_and_refocus,
        "results-expand-all": self._expand_all_results,
        "results-collapse-all": self._collapse_all_results,
        "results-delete-run": self._delete_selected_run,
        "output-generate-change-review": self._run_generate_change_review,
        "setup-edit-program-dir": lambda: self._open_dir_picker("program_dir", label="program_dir"),
        "setup-edit-abb-dir": lambda: self._open_dir_picker("ABB_lib_dir", label="ABB_lib_dir"),
        "setup-edit-other-lib-dirs": lambda: self._open_dir_picker(
            "other_lib_dirs", label="other_lib_dirs", is_list=True
        ),
        "setup-edit-other-lib-dirs-remove": self._remove_other_lib_dir,
        "setup-toggle-mode": self._toggle_setup_mode,
        "setup-edit-icf-dir": lambda: self._open_dir_picker("icf_dir", label="icf_dir"),
        "settings-toggle-run-history": lambda: self._toggle_app_section_flag(
            "run_history", "enabled", label="run history"
        ),
        "settings-edit-run-history-limit": lambda: self._queue_app_int_prompt(
            "run_history", "limit", label="keep last N runs"
        ),
        "settings-toggle-debug": self._toggle_app_debug,
        "settings-edit-output-retention": lambda: self._queue_app_int_prompt(
            "output", "retention_lines", label="session output retention"
        ),
        "settings-edit-review-output-dir": self._open_review_output_dir_picker,
        "menu-help": self._open_help_popup,
    }
    action = button_actions.get(button_id)
    if action is not None:
        action()
        return
    self._handle_toolbar_action(button_id)


if TYPE_CHECKING:

    class _TextualActionsMixin:
        def present_request(self, request: InteractionRequest, on_response_fn: Any | None = None) -> None: ...
        async def present_request_async(self, request: InteractionRequest) -> object: ...
        def _schedule_ui_coroutine(self, coroutine_factory: Any, *, fallback_fn: Any | None = None) -> None: ...
        def _complete_request(self, request: InteractionRequest, response: object) -> None: ...
        def _resolve_request(self, request: InteractionRequest, response: object) -> None: ...
        def _refresh_summary(self) -> None: ...
        def _set_active_action(self, action_id: str | None) -> None: ...
        def _clear_output_widget(self, output_widget: Any) -> None: ...
        def _append_output_line_to_widget(
            self, output_widget: Any, line_text: str, *, previous_line: str | None
        ) -> str: ...
        def _trim_session_output_lines(self) -> int: ...
        def _rebuild_output_widget(self, output_widget: Any) -> None: ...
        def _capture_error_modal_output(self, text: str) -> str | None: ...
        def _show_error_modal(self, title: str, message: str) -> None: ...
        def _on_error_modal_closed(self, _result: object | None = None) -> None: ...
        def _report_error(self, title: str, message: str) -> None: ...
        def _write_output(self, text: str) -> None: ...
        def _call_on_ui(self, callback: Any, *args: object, **kwargs: object) -> None: ...
        def _emit_output_from_thread(self, text: str) -> None: ...
        def _clear_session_output(self) -> None: ...
        def _clear_output_and_refocus(self) -> None: ...
        def _finish_action(self, dirty: bool = False, *, clear_dirty_on_success: bool = False) -> None: ...
        def _interaction_screen_active(self) -> bool: ...
        def _handle_toolbar_action(self, button_id: str) -> None: ...
        def on_click(self, event: Any) -> None: ...
        def _project_loaded(self) -> bool: ...
        def _interaction_locked(self) -> bool: ...
        def _load_project_object(self, project: Any) -> None: ...
        def _start_project_ast_refresh(self) -> None: ...
        def _finish_project_ast_refresh(self, result: object | None) -> None: ...
        def _open_project_browser(self) -> None: ...
        def _confirm_delete_configuration(self, path: Path) -> None: ...
        def _new_project(self) -> None: ...
        def _persist_project(self) -> bool: ...
        def _show_setup_no_project(self) -> None: ...
        def _show_results_no_project(self) -> None: ...
        def action_show_analyze(self) -> None: ...
        def action_show_setup(self) -> None: ...
        def action_show_settings(self) -> None: ...
        def action_show_results(self) -> None: ...
        def action_show_output(self) -> None: ...
        def action_show_help(self) -> None: ...
        def action_toggle_results_empty(self) -> None: ...
        def action_prompt_view_filter(self) -> None: ...
        def action_copy_output(self) -> None: ...
        def action_quit_shell(self) -> None: ...
        def action_quit(self) -> None: ...
        def action_cancel_run(self) -> None: ...
        def action_clear_output(self) -> None: ...
        def action_save_config(self) -> None: ...
        def action_back(self) -> None: ...
        def _request_quit_shell(self) -> None: ...
        def _request_cancel_active_action(self) -> None: ...
        def action_focus_next_control(self) -> None: ...
        def action_focus_previous_control(self) -> None: ...
        def _start_action_thread(self, work: Any, *, label: str, action_id: str) -> threading.Thread: ...
        def _start_action(
            self,
            label: str,
            action_fn: Any,
            *,
            action_id: str,
            marks_dirty: bool = False,
            clear_dirty_on_success: bool = False,
            cancellable: bool = False,
        ) -> None: ...
        def _refresh_view(self) -> None: ...
        def _refresh_shell_state(self) -> None: ...
        def on_button_pressed(self, event: Any) -> None: ...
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
        _finish_action = _finish_action
        _interaction_screen_active = _interaction_screen_active
        _handle_toolbar_action = _handle_toolbar_action
        on_click = on_click
        _project_loaded = _project_loaded
        _interaction_locked = _interaction_locked
        _load_project_object = _load_project_object
        _start_project_ast_refresh = _start_project_ast_refresh
        _finish_project_ast_refresh = _finish_project_ast_refresh
        _open_project_browser = _open_project_browser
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
        action_prompt_view_filter = action_prompt_view_filter
        action_copy_output = action_copy_output
        action_quit_shell = action_quit_shell
        action_quit = action_quit
        action_cancel_run = action_cancel_run
        action_clear_output = action_clear_output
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
