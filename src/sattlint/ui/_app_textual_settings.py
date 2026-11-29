from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .. import config as config_module
from ..change_review.settings import resolve_review_output_dir
from ..config.string_capacities import (
    STRING_CAPACITY_KEYS,
    standard_string_capacities_dict,
)
from ._app_textual_setup_display import (
    _setup_toggle_text,
    _setup_value_text,
)
from ._app_textual_shared import (
    _TEXTUAL_BUTTON,
    _TEXTUAL_DIRECTORY_TREE,
    _TEXTUAL_HORIZONTAL,
    _TEXTUAL_QUERY_ERRORS,
    _TEXTUAL_STATIC,
    _TEXTUAL_VERTICAL,
    InteractionRequest,
)
from ._app_textual_widgets import _FileBrowserScreen

_DEFAULT_RUN_HISTORY_LIMIT = 50
_DEFAULT_OUTPUT_RETENTION_LINES = 4000

_CAPACITY_GROUP_ID = "setup-group-capacities"
_CAPACITY_BUTTON_PREFIX = "setup-edit-capacity-"
_CAPACITY_LABEL_PREFIX = "setup-label-capacity-"


def _section_value(self: Any, key: str, subkey: str, default: object) -> object:
    section = self._cfg.get(key)
    if isinstance(section, dict):
        mapping = cast(dict[str, object], section)
        return mapping.get(subkey, default)
    return default


def _string_capacity_table(self: Any) -> dict[str, object]:
    """The project's capacities as a mutable table, standard values when unset."""
    table = self._cfg.get("string_capacities")
    if isinstance(table, Mapping):
        return dict(cast(Mapping[str, object], table))
    return dict(standard_string_capacities_dict())


def _refresh_string_capacity_labels(self: Any) -> None:
    table = _string_capacity_table(self)

    def _safe_update(widget_id: str, text: object) -> None:
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one(f"#{widget_id}", _TEXTUAL_STATIC).update(text)

    for key in STRING_CAPACITY_KEYS:
        _safe_update(f"{_CAPACITY_LABEL_PREFIX}{key}", str(table.get(key, "")))


def _ensure_string_capacity_editor(self: Any) -> None:
    """Mount the String Capacities card into Configuration Settings once."""
    try:
        self.query_one(f"#{_CAPACITY_GROUP_ID}")
    except _TEXTUAL_QUERY_ERRORS:
        pass
    else:
        self._refresh_string_capacity_labels()
        return
    try:
        settings_col = self.query_one("#setup-settings-col", _TEXTUAL_VERTICAL)
    except _TEXTUAL_QUERY_ERRORS:
        return

    table = _string_capacity_table(self)
    rows = [
        _TEXTUAL_HORIZONTAL(
            _TEXTUAL_BUTTON(
                f"Set {key}",
                id=f"{_CAPACITY_BUTTON_PREFIX}{key}",
                classes="raised-button setup-row-button",
            ),
            _TEXTUAL_STATIC(
                str(table.get(key, "")),
                id=f"{_CAPACITY_LABEL_PREFIX}{key}",
                classes="setup-row-label",
            ),
            classes="setup-row",
        )
        for key in STRING_CAPACITY_KEYS
    ]
    settings_col.mount(
        _TEXTUAL_VERTICAL(
            _TEXTUAL_STATIC("String Capacities", classes="settings-card-title"),
            *rows,
            id=_CAPACITY_GROUP_ID,
            classes="settings-group-box",
        )
    )
    self.call_after_refresh(self._refresh_string_capacity_labels)


def _prompt_string_capacity(self: Any, key: str, *, label: str) -> None:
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

    def _apply_response(response: object) -> None:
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
        self._cfg["string_capacities"] = table
        self._mark_setup_changed(f"Updated {label} to {value}.")

    self.present_request(request, on_response_fn=_apply_response)


def _handle_string_capacity_button(self: Any, button_id: str) -> bool:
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


def _refresh_settings_labels(self: Any) -> None:
    run_history_enabled = bool(_section_value(self, "run_history", "enabled", True))
    run_history_limit = _section_value(self, "run_history", "limit", _DEFAULT_RUN_HISTORY_LIMIT)
    retention = _section_value(self, "output", "retention_lines", _DEFAULT_OUTPUT_RETENTION_LINES)
    debug = bool(self._cfg.get("debug", False))
    review_dir = resolve_review_output_dir(self._cfg)

    def _safe_update(widget_id: str, text: object) -> None:
        with suppress(*_TEXTUAL_QUERY_ERRORS):
            self.query_one(f"#{widget_id}", _TEXTUAL_STATIC).update(text)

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


def _settings_note_text(self: Any) -> str:
    return (
        "App-level settings are saved automatically to your user config (config.toml) and apply to every "
        "configuration. Configuration settings stay in the Configuration Settings view and are saved automatically."
    )


def _mark_settings_changed(self: Any, message: str) -> None:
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


def _apply_output_retention(self: Any) -> None:
    """Trim the live session output after the retention setting changed."""
    if not tuple(getattr(self, "children", ())):
        return
    try:
        output_widget = self.query_one("#output")
    except _TEXTUAL_QUERY_ERRORS:
        return
    if self._trim_session_output_lines():
        self._rebuild_output_widget(output_widget)


def _open_review_output_dir_picker(self: Any) -> None:
    if _TEXTUAL_DIRECTORY_TREE is None:
        self._queue_app_text_prompt(
            "review",
            "output_dir",
            label="review output folder",
            message="Enter the directory where Change Review artifacts are written. Leave blank to use the default directory.",
        )
        return
    current = resolve_review_output_dir(self._cfg)
    start_paths = [current] if current.is_dir() else [Path.home()]

    def _on_dir_result(result: object) -> None:
        if not isinstance(result, Path):
            return
        review = dict(cast(dict[str, object], self._cfg.get("review") or {}))
        review["output_dir"] = str(result)
        self._cfg["review"] = review
        self._mark_settings_changed("Updated review output folder.")

    self.push_screen(_FileBrowserScreen(start_paths=start_paths, directory_only=True), _on_dir_result)


def _toggle_app_section_flag(self: Any, key: str, subkey: str, *, label: str) -> None:
    section = cast(object, self._cfg.get(key))
    section_map: dict[str, object]
    if isinstance(section, dict):
        section_map = cast(dict[str, object], section)
    else:
        section_map = {}
        self._cfg[key] = section_map
    section_map[subkey] = not bool(section_map.get(subkey, False))
    self._mark_settings_changed(f"Updated {label}.")


def _toggle_app_debug(self: Any) -> None:
    self._cfg["debug"] = not bool(self._cfg.get("debug", False))
    self._mark_settings_changed("Updated debug logging.")


def _prompt_app_int(self: Any, key: str, subkey: str, *, label: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    request = InteractionRequest(
        kind="prompt",
        title=f"Set {label}",
        message=f"Enter a positive integer for {label}.",
        default="" if current is None else str(current),
    )

    def _apply_response(response: object) -> None:
        raw_value = str(response or "").strip()
        try:
            value = int(raw_value)
        except ValueError:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        if value <= 0:
            self._report_error("Invalid value", f"{label} must be a positive integer.")
            return
        section = cast(object, self._cfg.get(key))
        section_map: dict[str, object]
        if isinstance(section, dict):
            section_map = cast(dict[str, object], section)
        else:
            section_map = {}
            self._cfg[key] = section_map
        section_map[subkey] = value
        self._mark_settings_changed(f"Updated {label} to {value}.")

    self.present_request(request, on_response_fn=_apply_response)


async def _prompt_app_int_async(self: Any, key: str, subkey: str, *, label: str) -> None:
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
    section = cast(object, self._cfg.get(key))
    section_map: dict[str, object]
    if isinstance(section, dict):
        section_map = cast(dict[str, object], section)
    else:
        section_map = {}
        self._cfg[key] = section_map
    section_map[subkey] = value
    self._mark_settings_changed(f"Updated {label} to {value}.")


def _queue_app_int_prompt(self: Any, key: str, subkey: str, *, label: str) -> None:
    self._schedule_ui_coroutine(
        lambda: self._prompt_app_int_async(key, subkey, label=label),
        fallback_fn=lambda: self._prompt_app_int(key, subkey, label=label),
    )


def _prompt_app_text(self: Any, key: str, subkey: str, *, label: str, message: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    request = InteractionRequest(
        kind="prompt",
        title=f"Set {label}",
        message=message,
        default="" if current is None else str(current),
    )

    def _apply_response(response: object) -> None:
        value = str(response or "").strip()
        section = cast(object, self._cfg.get(key))
        section_map: dict[str, object]
        if isinstance(section, dict):
            section_map = cast(dict[str, object], section)
        else:
            section_map = {}
            self._cfg[key] = section_map
        section_map[subkey] = value
        self._mark_settings_changed(f"Updated {label}.")

    self.present_request(request, on_response_fn=_apply_response)


async def _prompt_app_text_async(self: Any, key: str, subkey: str, *, label: str, message: str) -> None:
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
    section = cast(object, self._cfg.get(key))
    section_map: dict[str, object]
    if isinstance(section, dict):
        section_map = cast(dict[str, object], section)
    else:
        section_map = {}
        self._cfg[key] = section_map
    section_map[subkey] = value
    self._mark_settings_changed(f"Updated {label}.")


def _queue_app_text_prompt(self: Any, key: str, subkey: str, *, label: str, message: str) -> None:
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
