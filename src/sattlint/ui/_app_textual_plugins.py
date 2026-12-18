# pyright: reportPrivateUsage=false, reportUnnecessaryIsInstance=false
"""Plugins view, installation modals, and environment management actions."""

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
from ..plugins.environment import detect_environment
from ..plugins.inventory import build_inventory
from ..plugins.models import (
    PluginEnvironment,
    PluginInstallRequest,
    PluginOperationResult,
    PluginRecord,
    PluginSourceKind,
    ResolutionPreview,
)
from ..plugins.service import InstallOutcome
from ..project import SattLintProjectFile
from ._app_textual_shared import InteractionRequest, _CompatStatic, _query_required, _QueryHost
from ._app_textual_widgets import _FileBrowserScreen

if TYPE_CHECKING:
    from textual.app import App
    from textual.widget import Widget


_SOURCE_LABELS: tuple[tuple[PluginSourceKind, str], ...] = (
    ("package-index", "Package index"),
    ("git", "Git URL"),
    ("wheel", "Wheel file"),
    ("local-directory", "Local directory"),
)
_STATUS_LABELS: dict[str, str] = {
    "active": "Active",
    "disabled": "Disabled",
    "installed": "Installed",
    "restart-required": "Restart required",
    "failed": "Failed",
    "update-available": "Update available",
}


@dataclass(frozen=True, slots=True)
class _PluginInstallModalResult:
    outcome: InstallOutcome
    request: PluginInstallRequest
    preview: ResolutionPreview


@dataclass(frozen=True, slots=True)
class _PluginRemoveChoice:
    remove_analyzer_keys: bool
    remove_settings_namespaces: bool


def preview_plugin_install(
    kind: PluginSourceKind,
    value: str,
    *,
    editable: bool,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> ResolutionPreview:
    return service.preview_install(
        kind,
        value,
        editable=editable,
        cancellation=cancellation,
        emit=emit,
    )


def install_plugin_from_request(
    request: PluginInstallRequest,
    distribution_name: str,
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    return service.install_plugin_request(
        request,
        distribution_name,
        cancellation=cancellation,
        emit=emit,
    )


def render_resolution_preview(preview: ResolutionPreview) -> str:
    lines = [
        f"Distribution: {preview.distribution} {preview.version}".strip(),
        f"Source: {preview.source.kind} {preview.source.value}".strip(),
    ]
    sections = (
        ("Required dependencies", preview.required_dependencies),
        ("Already satisfied", preview.satisfied_dependencies),
        ("Would install", preview.install),
        ("Would upgrade", preview.upgrade),
        ("Would downgrade", preview.downgrade),
        ("Conflicts", preview.conflicts),
        ("Blocked", preview.blocked_reasons),
    )
    for label, entries in sections:
        if entries:
            lines.append(f"{label}:")
            lines.extend(f"  {entry}" for entry in entries)
    if preview.source.editable:
        lines.append("Editable installation: yes")
    return "\n".join(lines)


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


class _PluginInstallModal(ModalScreen[_PluginInstallModalResult | None]):
    """Install or update one plugin, resolving dependencies before changing the environment."""

    BINDINGS: ClassVar[list[Binding]] = [Binding("escape", "cancel", "Cancel")]

    if TYPE_CHECKING:
        app: App[object]

    def __init__(
        self,
        *,
        mode: str = "install",
        initial_kind: PluginSourceKind = "package-index",
        initial_value: str = "",
        record: PluginRecord | None = None,
    ) -> None:
        super().__init__()
        self._mode = mode
        self._record = record
        self._source_kind: PluginSourceKind = initial_kind
        self._initial_value = initial_value
        self._busy = False
        self._cancellation: threading.Event | None = None
        self._preview: ResolutionPreview | None = None
        self._outcome: InstallOutcome | None = None
        self._dismiss_result: _PluginInstallModalResult | None = None
        self._status_lines: list[str] = []
        self._thread: threading.Thread | None = None

    def compose(self) -> ComposeResult:
        title = "Update plugin" if self._mode == "update" else "Install plugin"
        with Vertical(id="plugin-install-dialog"):
            yield _CompatStatic(title, id="plugin-install-title")
            if self._record is not None:
                yield _CompatStatic(
                    f"Current version: {self._record.version}. Updating {self._record.distribution}.",
                    id="plugin-install-update-note",
                )
            with Horizontal(id="plugin-source-choices"):
                for kind, label in _SOURCE_LABELS:
                    yield Button(
                        label,
                        id=f"plugin-source-{kind}",
                        classes="raised-button source-choice",
                        disabled=self._mode == "update" and kind != "package-index",
                    )
            with Horizontal(id="plugin-source-row"):
                yield Input(value=self._initial_value, id="plugin-source-value", placeholder="Package or Git URL")
                yield Button("Browse", id="plugin-install-browse", classes="raised-button dialog-button")
            yield Checkbox("Editable development installation", id="plugin-source-editable")
            yield Button("Resolve preview", id="plugin-resolve", classes="raised-button dialog-button")
            with VerticalScroll(id="plugin-preview-scroll"):
                yield _CompatStatic("", id="plugin-preview")
            yield Checkbox(
                "I understand this is third-party Python code that may execute during installation and loading, "
                "runs with my permissions, and verification does not sandbox it.",
                id="plugin-confirm",
            )
            with VerticalScroll(id="plugin-install-log-scroll"):
                yield _CompatStatic("", id="plugin-install-status")
            with Horizontal(id="plugin-install-actions"):
                yield Button(
                    "Install", id="plugin-install-confirm", classes="raised-button dialog-button", disabled=True
                )
                yield Button("Copy error", id="plugin-copy-error", classes="raised-button dialog-button")
                yield Button("Cancel", id="plugin-install-cancel", classes="raised-button dialog-button")

    def on_mount(self) -> None:
        self._sync_source_controls()
        self.query_one("#plugin-source-value", Input).focus()

    def _input(self) -> Input:
        widget = self.query_one("#plugin-source-value", Input)
        return widget

    def _confirm_checkbox(self) -> Checkbox:
        return self.query_one("#plugin-confirm", Checkbox)

    def _editable_checkbox(self) -> Checkbox:
        return self.query_one("#plugin-source-editable", Checkbox)

    def _sync_source_controls(self) -> None:
        for kind, _label in _SOURCE_LABELS:
            button = self.query_one(f"#plugin-source-{kind}", Button)
            button.set_class(kind == self._source_kind, "source-choice-selected")
        editable = self._source_kind == "local-directory" and self._mode != "update"
        editable_checkbox = self._editable_checkbox()
        editable_checkbox.disabled = not editable
        if not editable:
            editable_checkbox.value = False
        self._query_input_placeholder()

    def _query_input_placeholder(self) -> None:
        placeholders = {
            "package-index": "Distribution name or constraint",
            "git": "git+https://host/repo@tag",
            "wheel": "Path to .whl file",
            "local-directory": "Path to source directory",
        }
        self._input().placeholder = placeholders[self._source_kind]

    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None:
        try:
            self.app.call_from_thread(callback, *args, **kwargs)
        except (AttributeError, RuntimeError):
            callback(*args, **kwargs)

    def _append_status(self, line: str) -> None:
        if line:
            self._status_lines.append(line)
            self.query_one("#plugin-install-status", _CompatStatic).update("\n".join(self._status_lines))

    def _show_error(self, text: str) -> None:
        self._status_lines.append(text)
        self.query_one("#plugin-install-status", _CompatStatic).update("\n".join(self._status_lines))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.query_one("#plugin-resolve", Button).disabled = busy
        self.query_one("#plugin-install-confirm", Button).disabled = (
            busy or self._preview is None or not self._preview.can_install or not self._confirm_checkbox().value
        )
        for kind, _label in _SOURCE_LABELS:
            self.query_one(f"#plugin-source-{kind}", Button).disabled = busy or (
                self._mode == "update" and kind != "package-index"
            )
        self.query_one("#plugin-source-value", Input).disabled = busy
        self.query_one("#plugin-install-browse", Button).disabled = busy
        self._editable_checkbox().disabled = busy or self._source_kind != "local-directory"
        self._confirm_checkbox().disabled = busy or self._preview is None

    def _on_source_selected(self, kind: PluginSourceKind) -> None:
        if self._busy or self._mode == "update":
            return
        self._source_kind = kind
        self._sync_source_controls()

    def _start_resolve(self) -> None:
        if self._busy:
            return
        value = self._input().value
        editable = self._source_kind == "local-directory" and self._editable_checkbox().value
        self._preview = None
        self._status_lines = []
        self._append_status("Resolving dependencies...")
        self._cancellation = threading.Event()
        self._set_busy(True)
        cancellation = self._cancellation
        self._thread = threading.Thread(
            target=self._resolve_worker,
            args=(self._source_kind, value, editable, cancellation),
            daemon=True,
        )
        self._thread.start()

    def _resolve_worker(
        self,
        kind: PluginSourceKind,
        value: str,
        editable: bool,
        cancellation: threading.Event,
    ) -> None:
        try:
            preview = preview_plugin_install(
                kind,
                value,
                editable=editable,
                cancellation=cancellation,
                emit=lambda line: self._call_on_ui(self._append_status, line),
            )
        except Exception as exc:  # noqa: BLE001 - modal reports install errors instead of crashing
            self._call_on_ui(self._resolve_failed, exc)
            return
        self._call_on_ui(self._resolve_finished, preview)

    def _resolve_failed(self, exc: Exception) -> None:
        self._set_busy(False)
        self._show_error(f"Resolution failed: {exc}")

    def _resolve_finished(self, preview: ResolutionPreview) -> None:
        self._preview = preview
        self.query_one("#plugin-preview", _CompatStatic).update(render_resolution_preview(preview))
        self._set_busy(False)
        if preview.can_install:
            self._append_status("Resolution complete. Review the preview, confirm trust, then install.")
        else:
            self._append_status("Resolution refused. This plugin cannot be installed safely.")

    def _start_install(self) -> None:
        if self._busy or self._preview is None or not self._preview.can_install or not self._confirm_checkbox().value:
            return
        try:
            request = installer.validate_install_request(
                self._source_kind,
                self._input().value,
                editable=self._source_kind == "local-directory" and self._editable_checkbox().value,
            )
        except installer.PluginOperationError as exc:
            self._show_error(str(exc))
            return
        self._append_status("Installing plugin...")
        self._cancellation = threading.Event()
        self._set_busy(True)
        cancellation = self._cancellation
        preview = self._preview
        self._thread = threading.Thread(
            target=self._install_worker,
            args=(request, preview, cancellation),
            daemon=True,
        )
        self._thread.start()

    def _install_worker(
        self,
        request: PluginInstallRequest,
        preview: ResolutionPreview,
        cancellation: threading.Event,
    ) -> None:
        try:
            outcome = install_plugin_from_request(
                request,
                preview.distribution,
                cancellation=cancellation,
                emit=lambda line: self._call_on_ui(self._append_status, line),
            )
        except Exception as exc:  # noqa: BLE001 - modal keeps installer failures visible
            self._call_on_ui(self._install_exception, exc)
            return
        self._call_on_ui(self._install_finished, outcome, request, preview)

    def _install_exception(self, exc: Exception) -> None:
        self._set_busy(False)
        self._show_error(f"Installation failed: {exc}")

    def _install_finished(
        self,
        outcome: InstallOutcome,
        request: PluginInstallRequest,
        preview: ResolutionPreview,
    ) -> None:
        self._set_busy(False)
        result_payload = _PluginInstallModalResult(outcome=outcome, request=request, preview=preview)
        if not outcome.result.ok:
            self._show_error(outcome.result.error or "Installation failed.")
            return
        verification = outcome.verification
        if verification is not None and not verification.ok:
            self._dismiss_result = result_payload
            self._outcome = outcome
            self._show_error("Plugin installed, but verification failed:\n" + "\n".join(verification.errors))
            self.query_one("#plugin-install-confirm", Button).disabled = True
            self.query_one("#plugin-install-cancel", Button).label = "Close"
            return
        self._dismiss_result = result_payload
        self.dismiss(result_payload)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id.startswith("plugin-source-"):
            self._on_source_selected(button_id.removeprefix("plugin-source-"))  # type: ignore[arg-type]
            return
        if button_id == "plugin-install-browse":
            self._open_browser()
            return
        if button_id == "plugin-resolve":
            self._start_resolve()
            return
        if button_id == "plugin-install-confirm":
            self._start_install()
            return
        if button_id == "plugin-install-cancel":
            self.action_cancel()
            return
        if button_id == "plugin-copy-error":
            self.app.copy_to_clipboard("\n".join(self._status_lines))

    def _open_browser(self) -> None:
        if self._source_kind == "wheel":
            screen = _FileBrowserScreen(start_paths=[Path.home()], file_suffix=".whl")
        elif self._source_kind == "local-directory":
            screen = _FileBrowserScreen(start_paths=[Path.home()], directory_only=True)
        else:
            return

        def _selected(result: Path | str | None) -> None:
            if isinstance(result, Path):
                self._input().value = str(result)

        self.app.push_screen(screen, _selected)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "plugin-confirm":
            self._set_busy(self._busy)

    def action_cancel(self) -> None:
        if self._busy:
            if self._cancellation is not None:
                self._cancellation.set()
            return
        self.dismiss(self._dismiss_result)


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
                yield Button("Remove", id="plugin-remove-confirm", classes="raised-button dialog-button")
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
    _plugins_expanded: bool
    _plugins_restart_required: bool
    _plugins_pending_restart_keys: set[str]
    _plugins_pending_removed: list[PluginRecord]
    _plugins_update_versions: dict[str, str]
    _plugins_operation_running: bool
    _plugins_environment: PluginEnvironment | None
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
    def copy_to_clipboard(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _persist_project(self) -> bool: ...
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


def _plugins_detail_text(record: PluginRecord | None, *, selected_keys: set[str], expanded: bool) -> str:
    if record is None:
        return "Select a plugin to see its details."
    source_line = f"Source: {record.source.kind} {record.source.value}".strip()
    if not expanded:
        return "\n".join(
            [
                f"{record.distribution} {record.version}",
                f"Status: {_status_label(record.status)}",
                source_line,
                "Select Expand details to see distribution metadata and contributed analyzers.",
            ]
        )
    lines = [
        f"{record.distribution} {record.version}",
        f"Status: {_status_label(record.status)}",
        f"Description: {record.summary or '(none)'}",
        source_line,
        f"Editable: {'yes' if record.editable else 'no'}",
        f"Installation location: {record.location or '(unknown)'}",
    ]
    if record.failure:
        lines.append(f"Failure: {record.failure}")
    if record.entry_points:
        lines.append("Entry points:")
        lines.extend(f"  {entry.name} = {entry.value}" for entry in record.entry_points)
    if record.analyzers:
        lines.append("Contributed analyzers:")
        for analyzer in record.analyzers:
            selected = "yes" if analyzer.key.casefold() in selected_keys else "no"
            lines.extend(
                [
                    f"  {analyzer.key} - {analyzer.name}",
                    f"    Category: {analyzer.category}  Scope: {analyzer.scope}  Version: {analyzer.version}",
                    f"    Selected in open configuration: {selected}",
                    f"    Description: {analyzer.description or '(none)'}",
                ]
            )
    else:
        lines.append("Contributed analyzers: not verified yet.")
    if record.settings_namespaces:
        lines.append("Plugin settings namespaces:")
        lines.extend(f"  [analysis.plugin_settings.{namespace}]" for namespace in record.settings_namespaces)
    return "\n".join(lines)


def _plugins_environment_text(environment: PluginEnvironment) -> str:
    lines = [
        f"Python environment: {environment.environment_type}",
        f"Executable: {environment.executable}",
        f"Python version: {environment.python_version}",
        f"Site-packages: {environment.site_packages}",
    ]
    if not environment.install_supported:
        lines.append(f"Plugin changes disabled: {environment.refusal_reason}")
    return "\n".join(lines)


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


def _plugins_refresh_view(self: _PluginsHost) -> None:
    environment = detect_environment()
    self._plugins_environment = environment
    records = build_inventory(
        update_versions=self._plugins_update_versions,
        pending_restart_keys=self._plugins_pending_restart_keys,
        pending_removal=self._plugins_pending_removed,
    )
    self._plugins_records = records
    keys = [record.distribution_key for record in records]
    if self._plugins_selected_key not in keys:
        self._plugins_selected_key = keys[0] if keys else None
    list_view = _query_required(self, "#plugins-listview", ListView)
    list_view.clear()
    for record in records:
        list_view.append(ListItem(_CompatStatic(_plugins_row_text(record))))
    selected_index = keys.index(self._plugins_selected_key) if self._plugins_selected_key in keys else None
    if selected_index is not None:
        list_view.index = selected_index
    empty = _query_required(self, "#plugins-empty", _CompatStatic)
    empty.set_class(bool(records), "is-hidden")
    empty.update("No plugins installed")
    detail = _query_required(self, "#plugins-detail", _CompatStatic)
    selected = _plugins_selected_record(self)
    selected_keys = {key.casefold() for key in (self._project.analyzers if self._project is not None else ())}
    detail.update(_plugins_detail_text(selected, selected_keys=selected_keys, expanded=self._plugins_expanded))
    _query_required(self, "#plugins-environment", _CompatStatic).update(_plugins_environment_text(environment))
    toggle = self.query_one("#plugins-toggle-details", Button)
    toggle.label = "Collapse details" if self._plugins_expanded else "Expand details"
    for button_id in ("plugins-install", "plugins-refresh", "plugins-check-updates"):
        self.query_one(f"#{button_id}", Button).disabled = self._busy or self._plugins_operation_running
    copy_button = self.query_one("#plugins-copy-environment", Button)
    copy_button.disabled = False
    _plugins_refresh_buttons(self)
    banner = self.query_one("#plugins-restart-banner", _CompatStatic)
    banner.set_class(not self._plugins_restart_required, "is-hidden")
    if self._plugins_restart_required:
        banner.update("Plugins changed. Restart SattLint before running another analysis.")


def _plugins_refresh_buttons(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    disabled_reason = self._busy or self._plugins_operation_running or self._active_request is not None
    for button_id in ("plugins-toggle-details",):
        self.query_one(f"#{button_id}", Button).disabled = selected is None
    update_button = self.query_one("#plugins-update", Button)
    disable_button = self.query_one("#plugins-disable", Button)
    remove_button = self.query_one("#plugins-remove", Button)
    update_button.disabled = disabled_reason or selected is None or selected.update_version == ""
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


def _plugins_refresh_detail(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    selected_keys = {key.casefold() for key in (self._project.analyzers if self._project is not None else ())}
    self.query_one("#plugins-detail", _CompatStatic).update(
        _plugins_detail_text(selected, selected_keys=selected_keys, expanded=self._plugins_expanded)
    )


def _plugins_toggle_details(self: _PluginsHost) -> None:
    self._plugins_expanded = not self._plugins_expanded
    _plugins_refresh_view(self)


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


def _plugins_update_action(self: _PluginsHost) -> None:
    selected = _plugins_selected_record(self)
    if selected is None:
        return
    if self._busy or self._plugins_operation_running or self._active_request is not None:
        self.set_status("Finish the current operation before updating a plugin.", "warning")
        return
    request = service.update_request_for(selected)
    if request is None:
        self.set_status(f"Plugin {selected.distribution!r} cannot be updated automatically.", "warning")
        return

    def _finished(result: _PluginInstallModalResult | None) -> None:
        _plugins_install_finished(self, result)

    self.push_screen(
        _PluginInstallModal(
            mode="update",
            initial_kind="package-index",
            initial_value=selected.distribution,
            record=selected,
        ),
        _finished,
    )


def _plugins_install_finished(self: _PluginsHost, result: _PluginInstallModalResult | None) -> None:
    if result is None:
        return
    key = result.outcome.distribution_key
    outcome = result.outcome
    if not outcome.result.ok:
        self.set_status(outcome.result.error or "Plugin installation failed.", "error")
        return
    self._plugins_pending_restart_keys.add(key)
    self._plugins_restart_required = True
    self._plugins_update_versions.pop(key, None)
    if outcome.verification is not None and not outcome.verification.ok:
        self.set_status(
            f"Installed {result.preview.distribution}, but verification failed. Restart SattLint before analysis.",
            "error",
        )
    else:
        self.set_status(
            f"Installed {result.preview.distribution}. Restart SattLint before running another analysis.",
            "success",
        )
    _plugins_refresh_view(self)
    self._refresh_shell_state()


def _plugins_refresh_action(self: _PluginsHost) -> None:
    if self._busy or self._plugins_operation_running:
        return
    _plugins_refresh_view(self)
    self.set_status("Plugin inventory refreshed.", "info")


def _plugins_check_updates_action(self: _PluginsHost) -> None:
    if self._busy or self._plugins_operation_running or self._active_request is not None:
        self.set_status("Finish the current operation before checking for plugin updates.", "warning")
        return
    records = self._plugins_records

    def _run() -> None:
        outcome = service.check_updates(records)
        self._call_on_ui(_plugins_updates_finished, self, outcome)

    self._plugins_operation_running = True
    _plugins_refresh_view(self)
    threading.Thread(target=_run, daemon=True).start()


def _plugins_updates_finished(self: _PluginsHost, outcome: service.UpdateCheckOutcome) -> None:
    self._plugins_operation_running = False
    self._plugins_update_versions = outcome.as_mapping()
    if outcome.errors:
        self.set_status(f"Plugin update check finished with {len(outcome.errors)} error(s).", "warning")
    elif outcome.updates:
        self.set_status(f"Found {len(outcome.updates)} plugin update(s).", "success")
    else:
        self.set_status("All package-index plugins are up to date.", "info")
    _plugins_refresh_view(self)
    self._refresh_shell_state()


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
            service.set_plugin_disabled(selected.distribution_key, not enabling)
        except OSError as exc:
            self._report_error("Plugin state could not be saved", str(exc))
            return
        self._plugins_pending_restart_keys.add(selected.distribution_key)
        self._plugins_restart_required = True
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
        result = service.remove_plugin_record(record)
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
    if not self._persist_project():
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
    if not self._persist_project():
        self.set_status("Plugin removed, but plugin settings could not be saved.", "warning")


def _plugins_copy_environment_action(self: _PluginsHost) -> None:
    environment = self._plugins_environment
    if environment is None:
        return
    self.copy_to_clipboard(environment.executable)
    self.set_status("Copied the Python environment path.", "info")


def action_show_plugins(self: _PluginsHost) -> None:
    self._activate_view("plugins")


__all__ = [
    "_PluginInstallModal",
    "_PluginInstallModalResult",
    "_PluginRemoveChoice",
    "_PluginRemoveModal",
    "_TextualPluginsMixin",
    "_plugins_check_updates_action",
    "_plugins_copy_environment_action",
    "_plugins_disable_action",
    "_plugins_install_action",
    "_plugins_refresh_buttons",
    "_plugins_refresh_detail",
    "_plugins_refresh_view",
    "_plugins_remove_action",
    "_plugins_select_index",
    "_plugins_toggle_details",
    "_plugins_update_action",
    "action_show_plugins",
    "install_plugin_from_request",
    "preview_plugin_install",
    "render_resolution_preview",
]


if TYPE_CHECKING:

    class _TextualPluginsMixin:
        def action_show_plugins(self) -> None: ...
        def _plugins_refresh_view(self) -> None: ...
        def _plugins_refresh_buttons(self) -> None: ...
        def _plugins_select_index(self, index: int | None) -> None: ...
        def _plugins_toggle_details(self) -> None: ...
        def _plugins_install_action(self) -> None: ...
        def _plugins_update_action(self) -> None: ...
        def _plugins_refresh_action(self) -> None: ...
        def _plugins_check_updates_action(self) -> None: ...
        def _plugins_disable_action(self) -> None: ...
        def _plugins_remove_action(self) -> None: ...
        def _plugins_copy_environment_action(self) -> None: ...
else:

    class _TextualPluginsMixin:
        action_show_plugins = action_show_plugins
        _plugins_refresh_view = _plugins_refresh_view
        _plugins_refresh_buttons = _plugins_refresh_buttons
        _plugins_select_index = _plugins_select_index
        _plugins_toggle_details = _plugins_toggle_details
        _plugins_install_action = _plugins_install_action
        _plugins_update_action = _plugins_update_action
        _plugins_refresh_action = _plugins_refresh_action
        _plugins_check_updates_action = _plugins_check_updates_action
        _plugins_disable_action = _plugins_disable_action
        _plugins_remove_action = _plugins_remove_action
        _plugins_copy_environment_action = _plugins_copy_environment_action
