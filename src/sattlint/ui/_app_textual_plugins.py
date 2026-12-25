# pyright: reportPrivateUsage=false, reportUnnecessaryIsInstance=false
"""Plugins view, installation modals, and plugin management actions."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches, WrongType
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, ListItem, ListView

from ..config.types import ConfigDict
from ..plugins import installer, service
from ..plugins.inventory import build_inventory
from ..plugins.models import (
    PluginOperationResult,
    PluginRecord,
)
from ..plugins.service import InstallOutcome
from ..project import SattLintProjectFile
from ._app_textual_shared import InteractionRequest, _CompatStatic, _query_required, _QueryHost
from ._app_textual_widgets import _FileBrowserScreen

if TYPE_CHECKING:
    from textual.app import App
    from textual.widget import Widget


_STATUS_LABELS: dict[str, str] = {
    "active": "Active",
    "disabled": "Disabled",
    "installed": "Installed",
    "restart-required": "Restart required",
    "failed": "Failed",
}


@dataclass(frozen=True, slots=True)
class _PluginInstallModalResult:
    ok: bool
    title: str
    message: str
    output: str = ""
    outcome: InstallOutcome | None = None
    environment_changed: bool = False
    status_message: str = ""


def _single_line_status_message(message: str) -> str:
    return " ".join(line.strip() for line in message.splitlines() if line.strip())


@dataclass(frozen=True, slots=True)
class _PluginRemoveChoice:
    remove_analyzer_keys: bool
    remove_settings_namespaces: bool


def install_plugin_source(
    source: str,
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    return service.install_plugin_source(source, cancellation=cancellation, emit=emit)


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


class _PluginInstallModal(ModalScreen[_PluginInstallModalResult | None]):
    """Install a plugin from a source folder or Git URL."""

    BINDINGS: ClassVar[list[Binding]] = [Binding("escape", "cancel", "Cancel")]

    if TYPE_CHECKING:
        app: App[object]

    def __init__(self) -> None:
        super().__init__()
        self._install_source = ""
        self._busy = False
        self._cancellation: threading.Event | None = None
        self._status_lines: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="plugin-install-dialog"):
            yield _CompatStatic("Install plugin", id="plugin-install-title")
            with Vertical(id="plugin-install-body"):
                yield _CompatStatic(
                    "Choose a plugin source folder containing pyproject.toml, or enter a Git repository URL.",
                    id="plugin-install-description",
                )
                yield Input(
                    placeholder="Folder path or Git URL",
                    id="plugin-install-source",
                )
                with Horizontal(id="plugin-install-actions"):
                    yield Button("Browse folder", id="plugin-install-browse", classes="raised-button dialog-button")
                    yield Button(
                        "Install",
                        id="plugin-install-confirm",
                        classes="raised-button plugin-primary-button",
                        disabled=True,
                    )
                    yield Button("Cancel", id="plugin-install-cancel", classes="raised-button dialog-button")
                with VerticalScroll(id="plugin-install-log-scroll"):
                    yield _CompatStatic("", id="plugin-install-status")

    def on_mount(self) -> None:
        self._set_busy(False)
        self._source_input().focus()

    def _source_input(self) -> Input:
        return self.query_one("#plugin-install-source", Input)

    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None:
        try:
            self.app.call_from_thread(callback, *args, **kwargs)
        except (AttributeError, RuntimeError):
            callback(*args, **kwargs)

    def _append_status(self, line: str) -> None:
        if line:
            self._status_lines.append(line)
            self.query_one("#plugin-install-status", _CompatStatic).update("\n".join(self._status_lines[-5:]))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        confirm = self.query_one("#plugin-install-confirm", Button)
        source = self._source_input()
        confirm.disabled = busy or not source.value.strip()
        source.disabled = busy
        self.query_one("#plugin-install-browse", Button).disabled = busy

    def on_input_changed(self, event: Input.Changed) -> None:
        del event
        self._set_busy(self._busy)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        del event
        self._start_operation()

    def _open_browser(self) -> None:
        if self._busy:
            return
        screen = _FileBrowserScreen(start_paths=[Path.home()], directory_only=True)

        def _selected(result: Path | str | None) -> None:
            if not isinstance(result, Path):
                return
            try:
                installer.validate_install_request("local-directory", str(result))
            except installer.PluginOperationError as exc:
                self._source_input().value = ""
                self._append_status(str(exc))
                self._set_busy(False)
                return
            self._source_input().value = str(result)
            self._set_busy(False)
            self.query_one("#plugin-install-confirm", Button).focus()

        self.app.push_screen(screen, _selected)

    def _start_operation(self) -> None:
        if self._busy:
            return
        self._status_lines = []
        source = self._source_input().value.strip()
        if not source:
            return
        self._install_source = source
        self._append_status("Installing plugin...")
        cancellation = threading.Event()
        self._cancellation = cancellation
        self._set_busy(True)
        threading.Thread(target=self._operation_worker, args=(cancellation,), daemon=True).start()

    def _failure_title(self, *, cancelled: bool) -> str:
        if cancelled:
            return "Installation cancelled"
        return "Installation failed"

    def _exception_result(self, exc: Exception) -> _PluginInstallModalResult:
        cancelled = isinstance(exc, installer.PluginOperationError) and exc.cancelled
        if isinstance(exc, installer.PluginOperationError):
            message = str(exc)
            output = "\n".join(part for part in ("\n".join(self._status_lines), exc.output) if part)
        else:
            message = f"Installation failed: {type(exc).__name__}: {exc}"
            output = "\n".join(self._status_lines)
        return _PluginInstallModalResult(
            ok=False,
            title=self._failure_title(cancelled=cancelled),
            message=message,
            output=output,
            environment_changed=cancelled,
            status_message=_single_line_status_message(message),
        )

    def _operation_worker(self, cancellation: threading.Event) -> None:
        try:
            if self._install_source:
                outcome = install_plugin_source(
                    self._install_source,
                    cancellation=cancellation,
                    emit=lambda line: self._call_on_ui(self._append_status, line),
                )
            else:
                raise RuntimeError("No plugin source selected.")
        except Exception as exc:  # noqa: BLE001 - the failure screen reports the error
            self._call_on_ui(self._finish_operation, self._exception_result(exc))
            return
        base = "Plugin installed"
        if not outcome.result.ok:
            cancelled = outcome.result.cancelled
            message = outcome.result.error or "The installer did not complete."
            result = _PluginInstallModalResult(
                ok=False,
                title=self._failure_title(cancelled=cancelled),
                message=message,
                output=outcome.result.output,
                outcome=outcome,
                environment_changed=outcome.result.changed_environment,
                status_message=_single_line_status_message(message),
            )
        elif outcome.verification is not None and not outcome.verification.ok:
            message = "Installed, but verification failed: " + "; ".join(outcome.verification.errors)
            result = _PluginInstallModalResult(
                ok=False,
                title="Plugin verification failed",
                message=message,
                output=outcome.result.output,
                outcome=outcome,
                environment_changed=True,
                status_message=_single_line_status_message(message),
            )
        elif outcome.result.state_error:
            message = f"{outcome.result.state_error}\nRestart SattLint before running another analysis."
            result = _PluginInstallModalResult(
                ok=False,
                title="Plugin state could not be saved",
                message=message,
                output=outcome.result.output,
                outcome=outcome,
                environment_changed=True,
                status_message=_single_line_status_message(message),
            )
        else:
            analyzers = outcome.verification.analyzers if outcome.verification is not None else ()
            lines: list[str] = []
            if analyzers:
                lines.append("Contributed analyzers: " + ", ".join(analyzer.key for analyzer in analyzers) + ".")
            lines.append("Restart SattLint before running another analysis.")
            result = _PluginInstallModalResult(
                ok=True,
                title=base,
                message="\n".join(lines),
                output=outcome.result.output,
                outcome=outcome,
                environment_changed=True,
                status_message=f"{base}. Restart SattLint before running another analysis.",
            )
        self._call_on_ui(self._finish_operation, result)

    def _finish_operation(self, result: _PluginInstallModalResult) -> None:
        self._set_busy(False)
        self.dismiss(result)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "plugin-install-browse":
            self._open_browser()
        elif button_id == "plugin-install-confirm":
            self._start_operation()
        elif button_id == "plugin-install-cancel":
            self.action_cancel()

    def action_cancel(self) -> None:
        if self._busy:
            if self._cancellation is not None:
                self._cancellation.set()
            return
        self.dismiss(None)


class _PluginResultModal(ModalScreen[None]):
    """Success or failure screen after a plugin operation."""

    BINDINGS: ClassVar[list[Binding]] = [Binding("escape", "cancel", "Close")]

    if TYPE_CHECKING:
        app: App[object]

    def __init__(self, *, title: str, ok: bool, message: str, output: str = "") -> None:
        super().__init__()
        self._title = title
        self._ok = ok
        self._message = message
        self._output = output

    def compose(self) -> ComposeResult:
        show_output = bool(self._output) and not self._ok
        with Vertical(id="plugin-result-dialog"):
            yield _CompatStatic(
                self._title,
                id="plugin-result-title",
                classes="success" if self._ok else "failure",
            )
            with VerticalScroll(id="plugin-result-body"):
                yield _CompatStatic(self._message, id="plugin-result-message")
                if show_output:
                    yield _CompatStatic("Installer output", classes="plugin-section-label")
                    yield _CompatStatic(self._output, id="plugin-result-output")
            with Horizontal(id="plugin-result-actions"):
                if show_output:
                    yield Button("Copy output", id="plugin-result-copy", classes="raised-button dialog-button")
                yield Button("Close", id="plugin-result-close", classes="raised-button plugin-primary-button")

    def on_mount(self) -> None:
        self.call_after_refresh(self._fit_body)
        self.query_one("#plugin-result-close", Button).focus()

    def on_resize(self) -> None:
        self.call_after_refresh(self._fit_body)

    def _fit_body(self) -> None:
        body = self.query_one("#plugin-result-body", VerticalScroll)
        width = max(1, body.content_region.width)
        content_height = body.get_content_height(body.container_size, body.size, width)
        desired_height = content_height + 2
        max_dialog_height = max(1, int(self.size.height * 0.88))
        max_body_height = max(3, max_dialog_height - 9)
        body.styles.height = min(desired_height, max_body_height)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "plugin-result-copy":
            self.app.copy_to_clipboard(self._message + ("\n" + self._output if self._output else ""))
        elif button_id == "plugin-result-close":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class _PluginRemoveModal(ModalScreen[_PluginRemoveChoice | None]):
    """Remove a plugin, offering explicit cleanup of the open configuration."""

    BINDINGS: ClassVar[list[Binding]] = [Binding("escape", "cancel", "Cancel")]

    if TYPE_CHECKING:
        app: App[object]

    def __init__(
        self,
        *,
        record: PluginRecord,
        selected_analyzer_keys: tuple[str, ...],
        owned_settings_namespaces: tuple[str, ...],
        dependent_distributions: tuple[str, ...],
    ) -> None:
        super().__init__()
        self._record = record
        self._selected_analyzer_keys = selected_analyzer_keys
        self._owned_settings_namespaces = owned_settings_namespaces
        self._dependent_distributions = dependent_distributions

    def compose(self) -> ComposeResult:
        record = self._record
        detail_lines = [
            f"Remove {record.distribution} {record.version}?",
            f"Source: {record.source.kind} {record.source.value}".strip(),
            "Contributed analyzer keys: " + (", ".join(item.key for item in record.analyzers) or "none known"),
            "Shared dependencies are not removed.",
        ]
        if self._selected_analyzer_keys:
            detail_lines.append("Selected in the open configuration: " + ", ".join(self._selected_analyzer_keys))
        if self._dependent_distributions:
            detail_lines.append("Installed dependents: " + ", ".join(self._dependent_distributions))
        detail_lines.append("Other configuration files that reference its analyzers must be updated separately.")
        with Vertical(id="plugin-remove-dialog"):
            yield _CompatStatic("Remove plugin", id="plugin-remove-title")
            with VerticalScroll(id="plugin-remove-body"):
                yield _CompatStatic("\n".join(detail_lines), id="plugin-remove-detail")
                if self._selected_analyzer_keys:
                    yield Checkbox(
                        "Remove these analyzer keys from the currently open configuration.",
                        id="plugin-remove-analyzer-keys",
                    )
                if self._owned_settings_namespaces:
                    yield Checkbox(
                        "Remove the plugin settings namespace from the currently open configuration.",
                        id="plugin-remove-settings",
                    )
            with Horizontal(id="plugin-remove-actions"):
                yield Button("Remove", id="plugin-remove-confirm", classes="raised-button plugin-primary-button")
                yield Button("Cancel", id="plugin-remove-cancel", classes="raised-button dialog-button")

    def _checked(self, selector: str) -> bool:
        try:
            return bool(self.query_one(selector, Checkbox).value)
        except (NoMatches, WrongType):
            return False

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "plugin-remove-confirm":
            self.dismiss(
                _PluginRemoveChoice(
                    remove_analyzer_keys=self._checked("#plugin-remove-analyzer-keys"),
                    remove_settings_namespaces=self._checked("#plugin-remove-settings"),
                )
            )
        elif button_id == "plugin-remove-cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class _PluginsHost(_QueryHost, Protocol):
    _cfg: ConfigDict
    _project: SattLintProjectFile | None
    _busy: bool
    _active_request: InteractionRequest | None
    _active_view: str
    _plugins_records: tuple[PluginRecord, ...]
    _plugins_selected_key: str | None
    _plugins_restart_required: bool
    _plugins_pending_restart_keys: set[str]
    _plugins_pending_removed: list[PluginRecord]
    _plugins_operation_running: bool
    _analyze_selected_entry_ids: set[str]

    def query_one[WidgetT: Widget](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...
    def present_request(
        self,
        request: InteractionRequest,
        on_response_fn: Callable[[object], None] | None = None,
    ) -> None: ...
    def push_screen[ResultT](
        self, screen: ModalScreen[ResultT], callback: Callable[[ResultT | None], None] | None = None
    ) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
    def _advance_project_generation(self) -> int: ...
    def _refresh_view(self) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _call_on_ui(self, callback: Callable[..., object], *args: object, **kwargs: object) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def _activate_view(self, view_name: str) -> None: ...


def _plugins_selected_record(self: _PluginsHost) -> PluginRecord | None:
    for record in self._plugins_records:
        if record.distribution_key == self._plugins_selected_key:
            return record
    return None


def _plugins_row_text(record: PluginRecord) -> str:
    analyzer_count = len(record.analyzers)
    suffix = "analyzer" if analyzer_count == 1 else "analyzers"
    summary = f" - {record.summary}" if record.summary else ""
    return (
        f"{record.distribution} {record.version} [{_status_label(record.status)}] - {analyzer_count} {suffix}{summary}"
    )


def _plugins_detail_text(record: PluginRecord | None) -> str:
    if record is None:
        return "Select a plugin to see its details."
    source_line = f"Source: {record.source.kind} {record.source.value}".strip()
    return "\n".join(
        [
            f"{record.distribution} {record.version}",
            f"Status: {_status_label(record.status)}",
            source_line,
        ]
    )


def _plugins_owned_settings_namespaces(self: _PluginsHost, record: PluginRecord) -> tuple[str, ...]:
    project = self._project
    if project is None:
        return ()
    analysis = project.data.get("analysis")
    if not isinstance(analysis, dict):
        return ()
    plugin_settings = analysis.get("plugin_settings")
    if not isinstance(plugin_settings, dict):
        return ()
    owned = {key.casefold() for key in plugin_settings if isinstance(key, str)}
    return tuple(namespace for namespace in record.settings_namespaces if namespace.casefold() in owned)


def _plugins_selected_analyzer_keys(self: _PluginsHost, record: PluginRecord) -> tuple[str, ...]:
    project = self._project
    if project is None:
        return ()
    selected = {key.casefold() for key in project.analyzers}
    return tuple(analyzer.key for analyzer in record.analyzers if analyzer.key.casefold() in selected)


def _apply_plugins_list_index(list_view: ListView, index: int) -> None:
    """Sync the ListView index once the rebuilt items are mounted."""
    if 0 <= index < len(list_view.children):
        list_view.index = index


def _plugins_refresh_view(self: _PluginsHost) -> None:
    records = build_inventory(
        pending_restart_keys=self._plugins_pending_restart_keys,
        pending_removal=self._plugins_pending_removed,
    )
    self._plugins_records = records
    keys = [record.distribution_key for record in records]
    if self._plugins_selected_key not in keys:
        self._plugins_selected_key = None
    highlight_index = keys.index(self._plugins_selected_key) if self._plugins_selected_key in keys else None
    list_view = _query_required(self, "#plugins-listview", ListView)
    existing_labels = [
        str(getattr(next(iter(child.children), _CompatStatic("")), "renderable", "")) for child in list_view.children
    ]
    new_labels = [_plugins_row_text(record) for record in records]
    if existing_labels != new_labels:
        # ``ListView.append`` mounts items asynchronously, so assigning
        # ``index`` alone cannot highlight freshly appended items reliably.
        # Applying ``-highlight`` at creation keeps the selection visible even
        # when the queued reset from ``clear`` is processed afterwards.
        list_view.clear()
        for index, label in enumerate(new_labels):
            item = ListItem(_CompatStatic(label))
            if index == highlight_index:
                item.set_class(True, "-highlight")
            list_view.append(item)
        if highlight_index is not None:
            list_view.call_after_refresh(_apply_plugins_list_index, list_view, highlight_index)
    elif highlight_index is not None:
        list_view.index = highlight_index
        # A rebuild from an earlier refresh may still have a queued index
        # callback. Schedule this index too so the newest selection wins.
        list_view.call_after_refresh(_apply_plugins_list_index, list_view, highlight_index)
    empty = _query_required(self, "#plugins-empty", _CompatStatic)
    empty.set_class(bool(records), "is-hidden")
    empty.update("No plugins installed")
    detail = _query_required(self, "#plugins-detail", _CompatStatic)
    detail.update(_plugins_detail_text(_plugins_selected_record(self)))
    self.query_one("#plugins-install", Button).disabled = self._busy or self._plugins_operation_running
    _plugins_refresh_buttons(self)
    banner = self.query_one("#plugins-restart-banner", _CompatStatic)
    banner.set_class(not self._plugins_restart_required, "is-hidden")
    if self._plugins_restart_required:
        banner.update("Plugins changed. Restart SattLint before running another analysis.")


def _plugins_refresh_buttons(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    disabled_reason = self._busy or self._plugins_operation_running or self._active_request is not None
    disable_button = self.query_one("#plugins-disable", Button)
    remove_button = self.query_one("#plugins-remove", Button)
    disable_button.disabled = disabled_reason or selected is None
    remove_button.disabled = disabled_reason or selected is None
    disable_button.label = "Enable" if selected is not None and not selected.enabled else "Disable"


def _plugins_select_index(self: _PluginsHost, index: int | None) -> None:
    if index is None or not (0 <= index < len(self._plugins_records)):
        return
    record = self._plugins_records[index]
    if record.distribution_key == self._plugins_selected_key:
        return
    self._plugins_selected_key = record.distribution_key
    _plugins_refresh_detail(self)
    _plugins_refresh_buttons(self)


def _plugins_refresh_detail(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    self.query_one("#plugins-detail", _CompatStatic).update(_plugins_detail_text(selected))


def _plugins_start_operation(self: _PluginsHost, work: Callable[[], None]) -> None:
    self._plugins_operation_running = True
    _plugins_refresh_buttons(self)
    _plugins_refresh_view(self)

    def _run() -> None:
        try:
            work()
        finally:
            self._call_on_ui(_plugins_operation_done, self)

    threading.Thread(target=_run, daemon=True).start()


def _plugins_operation_done(self: _PluginsHost) -> None:
    self._plugins_operation_running = False
    _plugins_refresh_view(self)
    self._refresh_shell_state()


def _plugins_install_action(self: _PluginsHost) -> None:
    if self._busy or self._plugins_operation_running or self._active_request is not None:
        self.set_status("Finish the current operation before installing a plugin.", "warning")
        return

    def _finished(result: _PluginInstallModalResult | None) -> None:
        _plugins_install_finished(self, result)

    self.push_screen(_PluginInstallModal(), _finished)


def _plugins_install_finished(self: _PluginsHost, result: _PluginInstallModalResult | None) -> None:
    if result is None:
        return
    if result.outcome is not None:
        if result.environment_changed:
            key = result.outcome.distribution_key
            self._plugins_pending_restart_keys.add(key)
            self._plugins_restart_required = True
            self._advance_project_generation()
        _plugins_refresh_view(self)
        self._refresh_shell_state()
    cancelled = result.outcome is not None and result.outcome.result.cancelled
    level = "success" if result.ok else ("warning" if cancelled else "error")
    status_message = _single_line_status_message(result.status_message) or _single_line_status_message(result.message)
    self.set_status(status_message, level)
    self.push_screen(
        _PluginResultModal(
            title=result.title,
            ok=result.ok,
            message=result.message,
            output=result.output,
        )
    )


def _plugins_disable_action(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    if selected is None:
        return
    if self._busy or self._plugins_operation_running or self._active_request is not None:
        self.set_status("Finish the current operation before changing plugin activation.", "warning")
        return
    enabling = not selected.enabled
    verb = "Enable" if enabling else "Disable"
    request = InteractionRequest(
        kind="confirm",
        title=f"{verb} plugin",
        message=f"{verb} {selected.distribution} {selected.version}?",
        note="Restart SattLint after changing plugin activation.",
    )

    def _confirmed(response: object) -> None:
        if not bool(response):
            return
        try:
            service.set_plugin_disabled(selected.distribution_key, not enabling, record=selected)
        except OSError as exc:
            self._report_error("Plugin state could not be saved", str(exc))
            return
        self._plugins_pending_restart_keys.add(selected.distribution_key)
        self._plugins_restart_required = True
        self._advance_project_generation()
        self.set_status(
            f"{verb}d {selected.distribution}. Restart SattLint before running another analysis.", "success"
        )
        _plugins_refresh_view(self)
        self._refresh_shell_state()

    self.present_request(request, _confirmed)


def _plugins_remove_action(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    if selected is None:
        return
    if self._busy or self._plugins_operation_running or self._active_request is not None:
        self.set_status("Finish the current operation before removing a plugin.", "warning")
        return
    selected_keys = _plugins_selected_analyzer_keys(self, selected)
    owned_namespaces = _plugins_owned_settings_namespaces(self, selected)
    dependents = installer.reverse_dependencies(selected.distribution)
    if dependents:
        self._report_error(
            "Cannot remove plugin",
            f"{selected.distribution} is required by: {', '.join(dependents)}. Remove those distributions first.",
        )
        return

    def _choice(result: _PluginRemoveChoice | None) -> None:
        if result is None:
            return
        _plugins_remove_confirmed(self, selected, result)

    self.push_screen(
        _PluginRemoveModal(
            record=selected,
            selected_analyzer_keys=selected_keys,
            owned_settings_namespaces=owned_namespaces,
            dependent_distributions=dependents,
        ),
        _choice,
    )


def _plugins_remove_confirmed(self: _PluginsHost, record: PluginRecord, choice: _PluginRemoveChoice) -> None:
    def _work() -> None:
        try:
            result = service.remove_plugin_record(record)
        except Exception as exc:  # noqa: BLE001 - the failure is reported in the UI
            result = PluginOperationResult(
                ok=False,
                cancelled=False,
                output="",
                error=f"Removal failed: {type(exc).__name__}: {exc}",
            )
        self._call_on_ui(_plugins_remove_finished, self, record, choice, result)

    _plugins_start_operation(self, _work)


def _plugins_remove_finished(
    self: _PluginsHost,
    record: PluginRecord,
    choice: _PluginRemoveChoice,
    result: PluginOperationResult,
) -> None:
    self._plugins_operation_running = False
    if result.ok:
        if choice.remove_analyzer_keys:
            _plugins_remove_analyzer_keys_from_project(self, record)
        if choice.remove_settings_namespaces:
            _plugins_remove_settings_from_project(self, record)
        self._plugins_pending_restart_keys.add(record.distribution_key)
        self._plugins_pending_removed.append(record)
        self._plugins_restart_required = True
        self._advance_project_generation()
        if result.state_error:
            self.set_status(
                f"Removed {record.distribution}, but {result.state_error}. "
                "Restart SattLint before running another analysis.",
                "warning",
            )
        else:
            self.set_status(
                f"Removed {record.distribution}. Restart SattLint before running another analysis.",
                "success",
            )
    elif result.cancelled:
        self.set_status("Plugin removal was cancelled. The inventory was refreshed for partial changes.", "warning")
    else:
        self._report_error("Plugin removal failed", result.error or "Unknown removal error.")
    _plugins_refresh_view(self)
    self._refresh_shell_state()


def _plugins_remove_analyzer_keys_from_project(self: _PluginsHost, record: PluginRecord) -> None:
    project = self._project
    if project is None:
        return
    remove = {analyzer.key.casefold() for analyzer in record.analyzers}
    if not remove:
        return
    current = list(project.data.get("analyzers", ()))
    project.data["analyzers"] = [key for key in current if key.casefold() not in remove]
    self._analyze_selected_entry_ids.difference_update(remove)
    if not self._persist_project(schedule_prewarm=False):
        self.set_status("Plugin removed, but the open configuration could not be updated.", "warning")


def _plugins_remove_settings_from_project(self: _PluginsHost, record: PluginRecord) -> None:
    project = self._project
    if project is None:
        return
    analysis = project.data.get("analysis")
    cfg_analysis = self._cfg.get("analysis")
    if not isinstance(analysis, dict) or not isinstance(cfg_analysis, dict):
        return
    plugin_settings = analysis.get("plugin_settings")
    if not isinstance(plugin_settings, dict):
        return
    remove = {namespace.casefold() for namespace in record.settings_namespaces}
    cleaned = {key: value for key, value in plugin_settings.items() if key.casefold() not in remove}
    analysis["plugin_settings"] = cleaned
    cfg_settings = cfg_analysis.get("plugin_settings")
    if isinstance(cfg_settings, dict):
        cfg_analysis["plugin_settings"] = {
            key: value for key, value in cfg_settings.items() if key.casefold() not in remove
        }
    if not self._persist_project(schedule_prewarm=False):
        self.set_status("Plugin removed, but plugin settings could not be saved.", "warning")


def action_show_plugins(self: _PluginsHost) -> None:
    self._activate_view("plugins")


__all__ = [
    "_PluginInstallModal",
    "_PluginInstallModalResult",
    "_PluginRemoveChoice",
    "_PluginRemoveModal",
    "_PluginResultModal",
    "_TextualPluginsMixin",
    "_plugins_disable_action",
    "_plugins_install_action",
    "_plugins_refresh_buttons",
    "_plugins_refresh_detail",
    "_plugins_refresh_view",
    "_plugins_remove_action",
    "_plugins_select_index",
    "action_show_plugins",
    "install_plugin_source",
]


if TYPE_CHECKING:

    class _TextualPluginsMixin:
        def action_show_plugins(self) -> None: ...
        def _plugins_refresh_view(self) -> None: ...
        def _plugins_refresh_buttons(self) -> None: ...
        def _plugins_select_index(self, index: int | None) -> None: ...
        def _plugins_install_action(self) -> None: ...
        def _plugins_disable_action(self) -> None: ...
        def _plugins_remove_action(self) -> None: ...
else:

    class _TextualPluginsMixin:
        action_show_plugins = action_show_plugins
        _plugins_refresh_view = _plugins_refresh_view
        _plugins_refresh_buttons = _plugins_refresh_buttons
        _plugins_select_index = _plugins_select_index
        _plugins_install_action = _plugins_install_action
        _plugins_disable_action = _plugins_disable_action
        _plugins_remove_action = _plugins_remove_action
