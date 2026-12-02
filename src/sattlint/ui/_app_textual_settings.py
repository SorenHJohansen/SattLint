# pyright: reportPrivateUsage=false, reportUnusedClass=false
# The UI modules share private setup helpers and widget aliases by design, and
# the settings mixin assigns these module-level functions as class attributes
# rather than calling them, so per-file analysis cannot see their consumers.

"""App-level Settings view editing behavior."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, overload

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches, WrongType
from textual.widgets import Button

from .. import config as config_module
from ..change_review.settings import resolve_review_output_dir
from ..config._narrow import is_str_keyed_dict
from ..config.string_capacities import (
    STRING_CAPACITY_KEYS,
    standard_string_capacities_dict,
)
from ..config.types import ConfigDict, ConfigObjectMap
from ._app_textual_setup_display import (
    _setup_toggle_text,
    _setup_value_text,
)
from ._app_textual_shared import (
    InteractionRequest,
    _CompatStatic,
    _InteractionResponse,
)
from ._app_textual_widgets import _FileBrowserScreen

if TYPE_CHECKING:
    from textual.screen import Screen
    from textual.widget import Widget

    from ._app_textual_actions import _WidgetHandle

_DEFAULT_RUN_HISTORY_LIMIT = 50
_DEFAULT_OUTPUT_RETENTION_LINES = 4000

_CAPACITY_GROUP_ID = "setup-group-capacities"
_CAPACITY_BUTTON_PREFIX = "setup-edit-capacity-"
_CAPACITY_LABEL_PREFIX = "setup-label-capacity-"


class _SettingsHost(Protocol):
    """The app state and seams the app-level Settings helpers act on."""

    _cfg: ConfigDict
    _app_only_cfg: ConfigObjectMap
    _active_request: InteractionRequest | None
    _app_settings_unsaved: bool
    children: Sequence[Widget]

    @overload
    def query_one(self, selector: str) -> _WidgetHandle: ...

    @overload
    def query_one[WidgetT](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...

    def call_after_refresh(self, callback: Callable[[], None]) -> None: ...
    def push_screen[ScreenResultT](
        self, screen: Screen[ScreenResultT], callback: Callable[[ScreenResultT | None], None]
    ) -> None: ...
    def present_request(
        self,
        request: InteractionRequest,
        on_response_fn: Callable[[_InteractionResponse], None] | None = None,
    ) -> None: ...
    async def present_request_async(self, request: InteractionRequest) -> _InteractionResponse: ...
    def _schedule_ui_coroutine(
        self,
        coroutine_factory: Callable[[], Awaitable[None]],
        *,
        fallback_fn: Callable[[], None] | None = None,
    ) -> None: ...

    def _project_loaded(self) -> bool: ...
    def _interaction_locked(self) -> bool: ...
    def _mark_setup_changed(self, message: str, *, reset_candidate_selection: bool = False) -> None: ...
    def _trim_session_output_lines(self) -> int: ...
    def _rebuild_output_widget(self, output_widget: _WidgetHandle) -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _apply_output_retention(self) -> None: ...
    def _refresh_summary(self) -> None: ...
    def _refresh_view(self) -> None: ...
    def _set_active_action(self, action_id: str | None) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def _mark_settings_changed(self, message: str) -> None: ...
    def _refresh_string_capacity_labels(self) -> None: ...
    def _prompt_string_capacity(self, key: str, *, label: str) -> None: ...
    def _queue_app_text_prompt(self, key: str, subkey: str, *, label: str, message: str) -> None: ...
    def _prompt_app_int(self, key: str, subkey: str, *, label: str) -> None: ...
    async def _prompt_app_int_async(self, key: str, subkey: str, *, label: str) -> None: ...
    def _prompt_app_text(self, key: str, subkey: str, *, label: str, message: str) -> None: ...
    async def _prompt_app_text_async(self, key: str, subkey: str, *, label: str, message: str) -> None: ...


def _section_table(cfg: ConfigDict, key: str) -> ConfigObjectMap:
    """The writable table stored under ``key``, installed when it is missing."""
    section = cfg.get(key)
    if is_str_keyed_dict(section):
        return section
    table: ConfigObjectMap = {}
    cfg[key] = table
    return table


def _section_value(self: _SettingsHost, key: str, subkey: str, default: object) -> object:
    section = self._cfg.get(key)
    if is_str_keyed_dict(section):
        return section.get(subkey, default)
    return default


def _string_capacity_table(self: _SettingsHost) -> ConfigObjectMap:
    """The project's capacities as a mutable table, standard values when unset."""
    table = self._cfg.get("string_capacities")
    if is_str_keyed_dict(table):
        return dict(table)
    return dict(standard_string_capacities_dict())


def _refresh_string_capacity_labels(self: _SettingsHost) -> None:
    table = _string_capacity_table(self)

    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    for key in STRING_CAPACITY_KEYS:
        _safe_update(f"{_CAPACITY_LABEL_PREFIX}{key}", str(table.get(key, "")))


def _ensure_string_capacity_editor(self: _SettingsHost) -> None:
    """Mount the String Capacities card into Configuration Settings once."""
    try:
        self.query_one(f"#{_CAPACITY_GROUP_ID}")
    except (NoMatches, WrongType):
        pass
    else:
        self._refresh_string_capacity_labels()
        return
    try:
        settings_col = self.query_one("#setup-settings-col", Vertical)
    except (NoMatches, WrongType):
        return

    table = _string_capacity_table(self)
    rows = [
        Horizontal(
            Button(
                f"Set {key}",
                id=f"{_CAPACITY_BUTTON_PREFIX}{key}",
                classes="raised-button setup-row-button",
            ),
            _CompatStatic(
                str(table.get(key, "")),
                id=f"{_CAPACITY_LABEL_PREFIX}{key}",
                classes="setup-row-label",
            ),
            classes="setup-row",
        )
        for key in STRING_CAPACITY_KEYS
    ]
    settings_col.mount(
        Vertical(
            _CompatStatic("String Capacities", classes="settings-card-title"),
            *rows,
            id=_CAPACITY_GROUP_ID,
            classes="settings-group-box",
        )
    )
    self.call_after_refresh(self._refresh_string_capacity_labels)


def _prompt_string_capacity(self: _SettingsHost, key: str, *, label: str) -> None:
    """Ask for one capacity and store it only when it is a positive integer."""
    if self._active_request is not None:
        return
    current = _string_capacity_table(self).get(key, "")
    request = InteractionRequest(
        kind="prompt",
        title=f"Set {label}",
        message=f"Enter a positive integer for {label}.",
        default="" if current is None else str(current),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "").strip()
        try:
            value = int(raw_value)
        except ValueError:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        if value <= 0:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        table = _string_capacity_table(self)
        table[key] = value
        _section_table(self._cfg, "string_capacities").update(table)
        self._mark_setup_changed(f"Updated {label} to {value}.")

    self.present_request(request, on_response_fn=_apply_response)


def _handle_string_capacity_button(self: _SettingsHost, button_id: str) -> bool:
    """Route a capacity button press; report whether the id belonged to one."""
    if not button_id.startswith(_CAPACITY_BUTTON_PREFIX):
        return False
    key = button_id[len(_CAPACITY_BUTTON_PREFIX) :]
    if key not in STRING_CAPACITY_KEYS:
        return False
    if not self._project_loaded() or self._interaction_locked():
        return True
    self._prompt_string_capacity(key, label=f"{key} capacity")
    return True


def _refresh_settings_labels(self: _SettingsHost) -> None:
    run_history_enabled = bool(_section_value(self, "run_history", "enabled", True))
    run_history_limit = _section_value(self, "run_history", "limit", _DEFAULT_RUN_HISTORY_LIMIT)
    retention = _section_value(self, "output", "retention_lines", _DEFAULT_OUTPUT_RETENTION_LINES)
    debug = bool(self._cfg.get("debug", False))
    review_dir = resolve_review_output_dir(self._cfg)

    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    _safe_update(
        "settings-label-run-history",
        _setup_toggle_text(
            run_history_enabled,
            enabled_detail="Completed runs are saved",
            disabled_detail="Runs are not saved",
        ),
    )
    _safe_update(
        "settings-label-run-history-limit",
        _setup_value_text(str(run_history_limit), f"Keep the most recent {run_history_limit} runs"),
    )
    _safe_update(
        "settings-label-debug",
        _setup_toggle_text(
            debug,
            enabled_detail="Verbose runtime logging",
            disabled_detail="Standard runtime logging",
        ),
    )
    _safe_update(
        "settings-label-output-retention",
        _setup_value_text(f"{retention} lines", "Live session output cap"),
    )
    _safe_update(
        "settings-label-review-output-dir",
        _setup_value_text(str(review_dir), "Where Change Review artifacts are written"),
    )


def _settings_note_text(self: _SettingsHost) -> str:
    return (
        "App-level settings are saved automatically to your user config (config.toml) and apply to every "
        "configuration. Configuration settings stay in the Configuration Settings view and are saved automatically."
    )


def _mark_settings_changed(self: _SettingsHost, message: str) -> None:
    for key in ("debug", "run_history", "output", "review"):
        if key in self._cfg:
            self._app_only_cfg[key] = self._cfg[key]
    try:
        config_module.save_app_settings(config_module.get_config_path(), self._app_only_cfg)
    except (OSError, ValueError) as exc:
        self._app_settings_unsaved = True
        self._report_error("Save failed", f"App settings could not be saved: {exc}")
    else:
        self._app_settings_unsaved = False
    self._apply_output_retention()
    self._refresh_summary()
    self._refresh_view()
    self._set_active_action(None)
    self._refresh_shell_state()
    self._write_output(message)


def _apply_output_retention(self: _SettingsHost) -> None:
    """Trim the live session output after the retention setting changed."""
    if not self.children:
        return
    try:
        output_widget = self.query_one("#output")
    except (NoMatches, WrongType):
        return
    if self._trim_session_output_lines():
        self._rebuild_output_widget(output_widget)


def _open_review_output_dir_picker(self: _SettingsHost) -> None:
    current = resolve_review_output_dir(self._cfg)
    start_paths = [current] if current.is_dir() else [Path.home()]

    def _on_dir_result(result: Path | str | None) -> None:
        if not isinstance(result, Path):
            return
        _section_table(self._cfg, "review")["output_dir"] = str(result)
        self._mark_settings_changed("Updated review output folder.")

    self.push_screen(_FileBrowserScreen(start_paths=start_paths, directory_only=True), _on_dir_result)


def _toggle_app_section_flag(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    section = _section_table(self._cfg, key)
    section[subkey] = not bool(section.get(subkey, False))
    self._mark_settings_changed(f"Updated {label}.")


def _toggle_app_debug(self: _SettingsHost) -> None:
    self._cfg["debug"] = not bool(self._cfg.get("debug", False))
    self._mark_settings_changed("Updated debug logging.")


def _prompt_app_int(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    request = InteractionRequest(
        kind="prompt",
        title=f"Set {label}",
        message=f"Enter a positive integer for {label}.",
        default="" if current is None else str(current),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "").strip()
        try:
            value = int(raw_value)
        except ValueError:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        if value <= 0:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        _section_table(self._cfg, key)[subkey] = value
        self._mark_settings_changed(f"Updated {label} to {value}.")

    self.present_request(request, on_response_fn=_apply_response)


async def _prompt_app_int_async(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    response = await self.present_request_async(
        InteractionRequest(
            kind="prompt",
            title=f"Set {label}",
            message=f"Enter a positive integer for {label}.",
            default="" if current is None else str(current),
        )
    )
    raw_value = str(response or "").strip()
    try:
        value = int(raw_value)
    except ValueError:
        self._report_error("Invalid value", f"{label} must be a positive integer.")
        return
    if value <= 0:
        self._report_error("Invalid value", f"{label} must be a positive integer.")
        return
    _section_table(self._cfg, key)[subkey] = value
    self._mark_settings_changed(f"Updated {label} to {value}.")


def _queue_app_int_prompt(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    self._schedule_ui_coroutine(
        lambda: self._prompt_app_int_async(key, subkey, label=label),
        fallback_fn=lambda: self._prompt_app_int(key, subkey, label=label),
    )


def _prompt_app_text(self: _SettingsHost, key: str, subkey: str, *, label: str, message: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    request = InteractionRequest(
        kind="prompt",
        title=f"Set {label}",
        message=message,
        default="" if current is None else str(current),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        value = str(response or "").strip()
        _section_table(self._cfg, key)[subkey] = value
        self._mark_settings_changed(f"Updated {label}.")

    self.present_request(request, on_response_fn=_apply_response)


async def _prompt_app_text_async(self: _SettingsHost, key: str, subkey: str, *, label: str, message: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    response = await self.present_request_async(
        InteractionRequest(
            kind="prompt",
            title=f"Set {label}",
            message=message,
            default="" if current is None else str(current),
        )
    )
    value = str(response or "").strip()
    _section_table(self._cfg, key)[subkey] = value
    self._mark_settings_changed(f"Updated {label}.")


def _queue_app_text_prompt(self: _SettingsHost, key: str, subkey: str, *, label: str, message: str) -> None:
    self._schedule_ui_coroutine(
        lambda: self._prompt_app_text_async(key, subkey, label=label, message=message),
        fallback_fn=lambda: self._prompt_app_text(key, subkey, label=label, message=message),
    )


if TYPE_CHECKING:

    class _TextualSettingsMixin:
        def _refresh_settings_labels(self) -> None: ...
        def _settings_note_text(self) -> str: ...
        def _refresh_string_capacity_labels(self) -> None: ...
        def _ensure_string_capacity_editor(self) -> None: ...
        def _prompt_string_capacity(self, key: str, *, label: str) -> None: ...
        def _handle_string_capacity_button(self, button_id: str) -> bool: ...
        def _mark_settings_changed(self, message: str) -> None: ...
        def _apply_output_retention(self) -> None: ...
        def _open_review_output_dir_picker(self) -> None: ...
        def _toggle_app_section_flag(self, key: str, subkey: str, *, label: str) -> None: ...
        def _toggle_app_debug(self) -> None: ...
        def _prompt_app_int(self, key: str, subkey: str, *, label: str) -> None: ...
        async def _prompt_app_int_async(self, key: str, subkey: str, *, label: str) -> None: ...
        def _queue_app_int_prompt(self, key: str, subkey: str, *, label: str) -> None: ...
        def _prompt_app_text(self, key: str, subkey: str, *, label: str, message: str) -> None: ...
        async def _prompt_app_text_async(self, key: str, subkey: str, *, label: str, message: str) -> None: ...
        def _queue_app_text_prompt(self, key: str, subkey: str, *, label: str, message: str) -> None: ...
else:

    class _TextualSettingsMixin:
        """Provides the app-level Settings view editing behavior."""

        _refresh_settings_labels = _refresh_settings_labels
        _settings_note_text = _settings_note_text
        _refresh_string_capacity_labels = _refresh_string_capacity_labels
        _ensure_string_capacity_editor = _ensure_string_capacity_editor
        _prompt_string_capacity = _prompt_string_capacity
        _handle_string_capacity_button = _handle_string_capacity_button
        _mark_settings_changed = _mark_settings_changed
        _apply_output_retention = _apply_output_retention
        _open_review_output_dir_picker = _open_review_output_dir_picker
        _toggle_app_section_flag = _toggle_app_section_flag
        _toggle_app_debug = _toggle_app_debug
        _prompt_app_int = _prompt_app_int
        _prompt_app_int_async = _prompt_app_int_async
        _queue_app_int_prompt = _queue_app_int_prompt
        _prompt_app_text = _prompt_app_text
        _prompt_app_text_async = _prompt_app_text_async
        _queue_app_text_prompt = _queue_app_text_prompt
