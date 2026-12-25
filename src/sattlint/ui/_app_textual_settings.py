# pyright: reportPrivateUsage=false
# The UI modules share private setup helpers and widget aliases by design.

"""Settings editors for the App Settings and Configuration Settings views."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Coroutine, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches, WrongType
from textual.widgets import Button

from .. import config as config_module
from ..application.update_check import UpdateStatus
from ..config._narrow import is_str_keyed_dict
from ..config.analysis import (
    icf_byte_limit,
    icf_byte_limit_ceiling,
    icf_byte_limit_requested,
    icf_file_limit,
    icf_file_limit_ceiling,
    icf_file_limit_requested,
    icf_project_byte_limit,
    icf_project_byte_limit_ceiling,
    icf_project_byte_limit_requested,
    project_byte_limit,
    project_byte_limit_ceiling,
    project_byte_limit_requested,
    source_byte_limit,
    source_byte_limit_ceiling,
    source_byte_limit_requested,
    unsafe_default_tokens,
)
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
    _SessionOutputLog,
)

if TYPE_CHECKING:
    from textual.screen import Screen
    from textual.widget import Widget

    from ._app_textual_actions import _WidgetHandle

_DEFAULT_RUN_HISTORY_LIMIT = 50
_DEFAULT_OUTPUT_RETENTION_LINES = 4000

_CAPACITY_GROUP_ID = "setup-group-capacities"
_CAPACITY_BUTTON_PREFIX = "setup-edit-capacity-"
_CAPACITY_LABEL_PREFIX = "setup-label-capacity-"

_LIMIT_GROUP_ID = "setup-group-limits"
_LIMIT_BUTTON_PREFIX = "setup-edit-limit-"
_LIMIT_LABEL_PREFIX = "setup-label-limit-"
_MIB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class _InputLimitSpec:
    """One project-level resource limit the Input Limits card edits."""

    key: str
    button_label: str
    label: str
    unit: str
    requested: Callable[[ConfigDict | None], int]
    effective: Callable[[ConfigDict | None], int]
    ceiling: Callable[[ConfigDict | None], int]


_INPUT_LIMIT_SPECS: tuple[_InputLimitSpec, ...] = (
    _InputLimitSpec(
        "source_byte_limit",
        "Source limit",
        "source file limit",
        "bytes",
        source_byte_limit_requested,
        source_byte_limit,
        source_byte_limit_ceiling,
    ),
    _InputLimitSpec(
        "project_byte_limit",
        "Configuration limit",
        "configuration source total",
        "bytes",
        project_byte_limit_requested,
        project_byte_limit,
        project_byte_limit_ceiling,
    ),
    _InputLimitSpec(
        "icf_byte_limit",
        "ICF file limit",
        "ICF file limit",
        "bytes",
        icf_byte_limit_requested,
        icf_byte_limit,
        icf_byte_limit_ceiling,
    ),
    _InputLimitSpec(
        "icf_project_byte_limit",
        "ICF configuration limit",
        "ICF configuration total",
        "bytes",
        icf_project_byte_limit_requested,
        icf_project_byte_limit,
        icf_project_byte_limit_ceiling,
    ),
    _InputLimitSpec(
        "icf_file_limit",
        "ICF file count",
        "ICF file count",
        "files",
        icf_file_limit_requested,
        icf_file_limit,
        icf_file_limit_ceiling,
    ),
)
_INPUT_LIMIT_KEYS = tuple(spec.key for spec in _INPUT_LIMIT_SPECS)


@dataclass(frozen=True, slots=True)
class _AnalysisSettingSpec:
    key: str
    button_label: str
    label: str
    kind: str
    default: int | float
    advanced: bool


_ANALYSIS_SETTING_SPECS: tuple[_AnalysisSettingSpec, ...] = (
    _AnalysisSettingSpec(
        "cyclomatic_module_threshold",
        "Module threshold",
        "module cyclomatic threshold",
        "int",
        20,
        False,
    ),
    _AnalysisSettingSpec(
        "cyclomatic_step_threshold",
        "Step threshold",
        "step cyclomatic threshold",
        "int",
        10,
        False,
    ),
    _AnalysisSettingSpec(
        "cyclomatic_equation_block_threshold",
        "Equation threshold",
        "equation block cyclomatic threshold",
        "int",
        10,
        False,
    ),
    _AnalysisSettingSpec(
        "fan_in_out_threshold",
        "Fan-in/out",
        "fan-in and fan-out threshold",
        "int",
        3,
        False,
    ),
    _AnalysisSettingSpec("module_grid", "Grid", "module grid", "float", 0.02, True),
    _AnalysisSettingSpec(
        "module_grid_tolerance",
        "Grid tolerance",
        "module grid tolerance",
        "float",
        0.00001,
        True,
    ),
)
_ANALYSIS_SETTING_KEYS = tuple(spec.key for spec in _ANALYSIS_SETTING_SPECS)

_ANALYSIS_GROUP_ID = "setup-group-analysis"
_ANALYSIS_BUTTON_PREFIX = "setup-edit-analysis-"
_ANALYSIS_LABEL_PREFIX = "setup-label-analysis-"
_TOKENS_BUTTON_ID = "setup-edit-analysis-unsafe-default-tokens"
_TOKENS_LABEL_ID = "setup-label-analysis-unsafe-default-tokens"
_LAYOUT_GROUP_ID = "setup-group-layout"
_CEILING_GROUP_ID = "settings-group-ceilings"
_CEILING_BUTTON_PREFIX = "settings-edit-ceiling-"
_CEILING_LABEL_PREFIX = "settings-label-ceiling-"
_CEILING_SPECS: tuple[tuple[str, str, int], ...] = (
    ("source_byte_limit_ceiling", "Source ceiling", 64 * _MIB),
    ("project_byte_limit_ceiling", "Configuration ceiling", 4096 * _MIB),
    ("icf_byte_limit_ceiling", "ICF file ceiling", 128 * _MIB),
    ("icf_project_byte_limit_ceiling", "ICF configuration ceiling", 1024 * _MIB),
    ("icf_file_limit_ceiling", "ICF file count ceiling", 512),
)
_CEILING_KEYS = tuple(key for key, _label, _default in _CEILING_SPECS)


class _SettingsHost(Protocol):
    """The app state and seams the app-level Settings helpers act on."""

    _cfg: ConfigDict
    _active_request: InteractionRequest | None
    _busy: bool
    _app_settings_unsaved: bool
    _show_advanced: bool
    _update_status: UpdateStatus | None
    _edited_analysis_keys: set[str]

    @property
    def _app_only_cfg(self) -> ConfigObjectMap: ...

    @property
    def children(self) -> Sequence[Widget]: ...

    def query_one[WidgetT: Widget](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...

    def call_after_refresh(self, callback: Callable[..., object], *args: object) -> bool: ...
    def push_screen[ScreenResultT](
        self, screen: Screen[ScreenResultT], callback: Callable[[ScreenResultT | None], None]
    ) -> object: ...
    def present_request(
        self,
        request: InteractionRequest,
        on_response_fn: Callable[[_InteractionResponse], None] | None = None,
    ) -> None: ...
    async def present_request_async(self, request: InteractionRequest) -> _InteractionResponse: ...
    def _schedule_ui_coroutine(
        self,
        coroutine_factory: Callable[[], Coroutine[object, object, None]],
        *,
        fallback_fn: Callable[[], None] | None = None,
    ) -> None: ...

    def _project_loaded(self) -> bool: ...
    def _interaction_locked(self) -> bool: ...
    def _mark_setup_changed(self, message: str, *, reset_candidate_selection: bool = False) -> None: ...
    def _refresh_project_scan(self) -> None: ...
    def _advance_project_generation(self) -> int: ...
    def _schedule_project_prewarm(self) -> None: ...
    def _trim_session_output_lines(self) -> int: ...
    def _rebuild_output_widget(self, output_widget: _WidgetHandle) -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _apply_output_retention(self) -> None: ...
    def _refresh_summary(self) -> None: ...
    def _refresh_view(self) -> None: ...
    def _set_active_action(self, action_id: str | None) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _mark_settings_changed(self, message: str) -> None: ...
    def _refresh_string_capacity_labels(self) -> None: ...
    def _prompt_string_capacity(self, key: str, *, label: str) -> None: ...
    def _ensure_analysis_settings_editor(self) -> None: ...
    def _ensure_layout_settings_editor(self) -> None: ...
    def _ensure_ceiling_editor(self) -> None: ...
    def _refresh_analysis_setting_labels(self) -> None: ...
    def _refresh_ceiling_labels(self) -> None: ...
    def _handle_analysis_setting_button(self, button_id: str) -> bool: ...
    def _prompt_analysis_setting(self, spec: _AnalysisSettingSpec) -> None: ...
    def _prompt_unsafe_default_tokens(self) -> None: ...
    def _prompt_ceiling(self, key: str, label: str, default: int) -> None: ...
    def _refresh_input_limit_labels(self) -> None: ...
    def _ensure_input_limits_editor(self) -> None: ...
    def _prompt_input_limit(self, key: str, *, label: str) -> None: ...
    def _handle_input_limit_button(self, button_id: str) -> bool: ...
    def _toggle_update_checks(self) -> None: ...
    def _check_for_updates_now(self) -> None: ...
    def _start_update_check(self, *, force: bool = False) -> None: ...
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
        self.query_one(f"#{_CAPACITY_GROUP_ID}", Vertical)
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
        numeric=True,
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


def _format_limit_mb(value: int) -> str:
    """A byte limit as a whole-MB upper bound, with no byte value shown."""
    return f"{(value + _MIB - 1) // _MIB} MB"


def _format_limit_value(value: int, unit: str) -> str:
    if unit == "files":
        return f"{value} files"
    return _format_limit_mb(value)


def _input_limit_label_text(config: ConfigDict | None, spec: _InputLimitSpec) -> Text | str:
    """The effective limit, with the request and user ceiling when they differ."""
    requested = spec.requested(config)
    effective = spec.effective(config)
    ceiling = spec.ceiling(config)
    if requested > ceiling:
        detail = (
            f"Requested {_format_limit_value(requested, spec.unit)}, "
            f"user ceiling {_format_limit_value(ceiling, spec.unit)}"
        )
    else:
        detail = None
    return _setup_value_text(_format_limit_value(effective, spec.unit), detail)


def _refresh_input_limit_labels(self: _SettingsHost) -> None:
    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    for spec in _INPUT_LIMIT_SPECS:
        _safe_update(f"{_LIMIT_LABEL_PREFIX}{spec.key}", _input_limit_label_text(self._cfg, spec))


def _ensure_input_limits_editor(self: _SettingsHost) -> None:
    """Mount the Input Limits card into Configuration Settings once."""
    try:
        self.query_one(f"#{_LIMIT_GROUP_ID}", Vertical)
    except (NoMatches, WrongType):
        pass
    else:
        self._refresh_input_limit_labels()
        return
    try:
        settings_col = self.query_one("#setup-settings-col", Vertical)
    except (NoMatches, WrongType):
        return

    rows = [
        Horizontal(
            Button(
                spec.button_label,
                id=f"{_LIMIT_BUTTON_PREFIX}{spec.key}",
                classes="raised-button setup-row-button",
            ),
            _CompatStatic(
                _input_limit_label_text(self._cfg, spec),
                id=f"{_LIMIT_LABEL_PREFIX}{spec.key}",
                classes="setup-row-label",
            ),
            classes="setup-row",
        )
        for spec in _INPUT_LIMIT_SPECS
    ]
    settings_col.mount(
        Vertical(
            _CompatStatic("Input Limits", classes="settings-card-title"),
            _CompatStatic("Resource limits for source files and ICF input.", classes="settings-help-text"),
            *rows,
            id=_LIMIT_GROUP_ID,
            classes="settings-group-box is-hidden",
        )
    )
    self.call_after_refresh(self._refresh_input_limit_labels)


def _prompt_input_limit(self: _SettingsHost, key: str, *, label: str) -> None:
    """Ask for one resource limit and save it only when it is positive."""
    spec = next((candidate for candidate in _INPUT_LIMIT_SPECS if candidate.key == key), None)
    if spec is None or self._active_request is not None:
        return
    requested = spec.requested(self._cfg)
    ceiling = spec.ceiling(self._cfg)
    if spec.unit == "files":
        shown = requested
        unit_prompt = "whole number of files"
    else:
        shown = (requested + _MIB - 1) // _MIB
        unit_prompt = "whole number of MB"
    request = InteractionRequest(
        kind="prompt",
        numeric=True,
        title=f"Set {label}",
        message=(
            f"Enter a positive {unit_prompt} for the {label}. "
            f"The user ceiling is {_format_limit_value(ceiling, spec.unit)}."
        ),
        default=str(shown),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "").strip()
        try:
            value = int(raw_value)
        except ValueError:
            self._report_error("Invalid value", f"The {label} must be a positive {unit_prompt}.")
            return
        if value <= 0:
            self._report_error("Invalid value", f"The {label} must be a positive {unit_prompt}.")
            return
        if value == shown:
            return
        stored = value if spec.unit == "files" else value * _MIB
        _section_table(self._cfg, "analysis")[key] = stored
        self._edited_analysis_keys.add(key)
        self._mark_setup_changed(f"Updated the {label} to {_format_limit_value(stored, spec.unit)}.")

    self.present_request(request, on_response_fn=_apply_response)


def _handle_input_limit_button(self: _SettingsHost, button_id: str) -> bool:
    """Route an Input Limits button press; report whether the id belonged to one."""
    if not button_id.startswith(_LIMIT_BUTTON_PREFIX):
        return False
    key = button_id[len(_LIMIT_BUTTON_PREFIX) :]
    spec = next((candidate for candidate in _INPUT_LIMIT_SPECS if candidate.key == key), None)
    if spec is None:
        return False
    if not self._project_loaded() or self._interaction_locked():
        return True
    self._prompt_input_limit(spec.key, label=spec.label)
    return True


def _analysis_table(self: _SettingsHost) -> ConfigObjectMap:
    return _section_table(self._cfg, "analysis")


def _analysis_config(self: _SettingsHost) -> ConfigObjectMap:
    """The analysis table for reading, without installing an empty one."""
    section = self._cfg.get("analysis")
    return dict(section) if is_str_keyed_dict(section) else {}


def _analysis_setting_value(self: _SettingsHost, spec: _AnalysisSettingSpec) -> int | float:
    value = _analysis_config(self).get(spec.key, spec.default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return spec.default
    return value


def _refresh_analysis_setting_labels(self: _SettingsHost) -> None:
    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    for spec in _ANALYSIS_SETTING_SPECS:
        configured = _analysis_config(self).get(spec.key)
        detail = "Built-in default" if configured is None else None
        _safe_update(
            f"{_ANALYSIS_LABEL_PREFIX}{spec.key}",
            _setup_value_text(str(_analysis_setting_value(self, spec)), detail),
        )
    tokens = _analysis_config(self).get("unsafe_default_tokens")
    token_values = ", ".join(str(value) for value in unsafe_default_tokens(self._cfg))
    _safe_update(
        _TOKENS_LABEL_ID,
        _setup_value_text(token_values, None if isinstance(tokens, list) else "Built-in default"),
    )


def _ensure_analysis_settings_editor(self: _SettingsHost) -> None:
    """Mount the normal Analysis Settings card into Configuration Settings once."""
    try:
        self.query_one(f"#{_ANALYSIS_GROUP_ID}", Vertical)
    except (NoMatches, WrongType):
        pass
    else:
        self._refresh_analysis_setting_labels()
        return
    try:
        settings_col = self.query_one("#setup-settings-col", Vertical)
    except (NoMatches, WrongType):
        return
    rows = [
        Horizontal(
            Button(
                spec.button_label, id=f"{_ANALYSIS_BUTTON_PREFIX}{spec.key}", classes="raised-button setup-row-button"
            ),
            _CompatStatic("", id=f"{_ANALYSIS_LABEL_PREFIX}{spec.key}", classes="setup-row-label"),
            classes="setup-row",
        )
        for spec in _ANALYSIS_SETTING_SPECS
        if not spec.advanced
    ]
    rows.insert(
        0,
        Horizontal(
            Button("Unsafe tokens", id=_TOKENS_BUTTON_ID, classes="raised-button setup-row-button"),
            _CompatStatic("", id=_TOKENS_LABEL_ID, classes="setup-row-label"),
            classes="setup-row",
        ),
    )
    settings_col.mount(
        Vertical(
            _CompatStatic("Analysis Settings", classes="settings-card-title"),
            _CompatStatic("Behavior thresholds used by the analyzers.", classes="settings-help-text"),
            *rows,
            id=_ANALYSIS_GROUP_ID,
            classes="settings-group-box",
        )
    )
    self.call_after_refresh(self._refresh_analysis_setting_labels)


def _ensure_layout_settings_editor(self: _SettingsHost) -> None:
    """Mount the advanced layout settings card into Configuration Settings once."""
    try:
        self.query_one(f"#{_LAYOUT_GROUP_ID}", Vertical)
    except (NoMatches, WrongType):
        pass
    else:
        self._refresh_analysis_setting_labels()
        return
    try:
        settings_col = self.query_one("#setup-settings-col", Vertical)
    except (NoMatches, WrongType):
        return
    rows = [
        Horizontal(
            Button(
                spec.button_label, id=f"{_ANALYSIS_BUTTON_PREFIX}{spec.key}", classes="raised-button setup-row-button"
            ),
            _CompatStatic("", id=f"{_ANALYSIS_LABEL_PREFIX}{spec.key}", classes="setup-row-label"),
            classes="setup-row",
        )
        for spec in _ANALYSIS_SETTING_SPECS
        if spec.advanced
    ]
    settings_col.mount(
        Vertical(
            _CompatStatic("Layout Settings", classes="settings-card-title"),
            _CompatStatic("Drawing grid and tolerance used by module layout checks.", classes="settings-help-text"),
            *rows,
            id=_LAYOUT_GROUP_ID,
            classes="settings-group-box is-hidden",
        )
    )
    self.call_after_refresh(self._refresh_analysis_setting_labels)


def _prompt_analysis_setting(self: _SettingsHost, spec: _AnalysisSettingSpec) -> None:
    if self._active_request is not None:
        return
    current = _analysis_setting_value(self, spec)
    request = InteractionRequest(
        kind="prompt",
        numeric=spec.kind == "int",
        title=f"Set {spec.label}",
        message=f"Enter a positive number for the {spec.label}.",
        default=str(current),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "").strip()
        try:
            value: int | float = int(raw_value) if spec.kind == "int" else float(raw_value)
        except ValueError:
            self._report_error("Invalid value", f"The {spec.label} must be a positive number.")
            return
        if value <= 0 or (spec.kind == "float" and not math.isfinite(value)):
            self._report_error("Invalid value", f"The {spec.label} must be a positive finite number.")
            return
        _analysis_table(self)[spec.key] = value
        self._edited_analysis_keys.add(spec.key)
        self._mark_setup_changed(f"Updated the {spec.label} to {value}.")

    self.present_request(request, on_response_fn=_apply_response)


def _prompt_unsafe_default_tokens(self: _SettingsHost) -> None:
    if self._active_request is not None:
        return
    current = ", ".join(str(value) for value in unsafe_default_tokens(self._cfg))
    request = InteractionRequest(
        kind="prompt",
        title="Set unsafe default tokens",
        message="Enter comma-separated tokens that mark an unsafe default.",
        default=current,
    )

    def _apply_response(response: _InteractionResponse) -> None:
        tokens = tuple(part.strip() for part in str(response or "").split(",") if part.strip())
        if not tokens:
            self._report_error("Invalid value", "Enter at least one token.")
            return
        _analysis_table(self)["unsafe_default_tokens"] = list(tokens)
        self._edited_analysis_keys.add("unsafe_default_tokens")
        self._mark_setup_changed("Updated the unsafe default tokens.")

    self.present_request(request, on_response_fn=_apply_response)


def _refresh_ceiling_labels(self: _SettingsHost) -> None:
    analysis = _analysis_config(self)

    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    for key, _label, default in _CEILING_SPECS:
        configured = analysis.get(key)
        value = configured if isinstance(configured, int) and not isinstance(configured, bool) else default
        unit = "files" if "file_limit" in key else "bytes"
        detail = "Built-in default" if configured is None else None
        _safe_update(f"{_CEILING_LABEL_PREFIX}{key}", _setup_value_text(_format_limit_value(value, unit), detail))


def _ensure_ceiling_editor(self: _SettingsHost) -> None:
    try:
        self.query_one(f"#{_CEILING_GROUP_ID}", Vertical)
    except (NoMatches, WrongType):
        pass
    else:
        self._refresh_ceiling_labels()
        return
    try:
        settings_col = self.query_one("#settings-settings-col", Vertical)
    except (NoMatches, WrongType):
        return
    rows = [
        Vertical(
            Button(label, id=f"{_CEILING_BUTTON_PREFIX}{key}", classes="raised-button settings-row-button"),
            _CompatStatic("", id=f"{_CEILING_LABEL_PREFIX}{key}", classes="setup-row-label"),
            classes="settings-row",
        )
        for key, label, _default in _CEILING_SPECS
    ]
    settings_col.mount(
        Vertical(
            _CompatStatic("User Analysis Ceilings", classes="settings-card-title"),
            _CompatStatic(
                "User-level upper bounds for the per-configuration resource limits.",
                classes="settings-help-text",
            ),
            *rows,
            id=_CEILING_GROUP_ID,
            classes="settings-group-box is-hidden",
        )
    )
    self.call_after_refresh(self._refresh_ceiling_labels)


def _prompt_ceiling(self: _SettingsHost, key: str, label: str, default: int) -> None:
    if self._active_request is not None:
        return
    configured = _analysis_config(self).get(key)
    current = configured if isinstance(configured, int) and not isinstance(configured, bool) else default
    unit = "files" if "file_limit" in key else "bytes"
    request = InteractionRequest(
        kind="prompt",
        numeric=True,
        title=f"Set {label}",
        message=f"Enter a positive {('number of files' if unit == 'files' else 'whole number of MB')}.",
        default=str(current if unit == "files" else (current + _MIB - 1) // _MIB),
    )

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "").strip()
        try:
            value = int(raw_value)
        except ValueError:
            self._report_error("Invalid value", "Enter a positive whole number.")
            return
        if value <= 0:
            self._report_error("Invalid value", "Enter a positive whole number.")
            return
        stored = value if unit == "files" else value * _MIB
        _analysis_table(self)[key] = stored
        app_analysis = self._app_only_cfg.get("analysis")
        if not is_str_keyed_dict(app_analysis):
            app_analysis = {}
            self._app_only_cfg["analysis"] = app_analysis
        app_analysis[key] = stored
        self._mark_settings_changed(f"Updated the {label}.")

    self.present_request(request, on_response_fn=_apply_response)


def _handle_analysis_setting_button(self: _SettingsHost, button_id: str) -> bool:
    if self._busy:
        return True
    if button_id == _TOKENS_BUTTON_ID:
        if not self._project_loaded() or self._interaction_locked():
            return True
        self._prompt_unsafe_default_tokens()
        return True
    if button_id.startswith(_ANALYSIS_BUTTON_PREFIX):
        key = button_id[len(_ANALYSIS_BUTTON_PREFIX) :]
        spec = next((candidate for candidate in _ANALYSIS_SETTING_SPECS if candidate.key == key), None)
        if spec is None:
            return False
        if not self._project_loaded() or self._interaction_locked():
            return True
        self._prompt_analysis_setting(spec)
        return True
    if button_id.startswith(_CEILING_BUTTON_PREFIX):
        key = button_id[len(_CEILING_BUTTON_PREFIX) :]
        entry = next((candidate for candidate in _CEILING_SPECS if candidate[0] == key), None)
        if entry is None:
            return False
        if self._active_request is not None:
            return True
        _key, label, default = entry
        self._prompt_ceiling(key, label, default)
        return True
    return False


def _refresh_settings_labels(self: _SettingsHost) -> None:
    run_history_enabled = bool(_section_value(self, "run_history", "enabled", True))
    run_history_limit = _section_value(self, "run_history", "limit", _DEFAULT_RUN_HISTORY_LIMIT)
    retention = _section_value(self, "output", "retention_lines", _DEFAULT_OUTPUT_RETENTION_LINES)
    debug = bool(self._cfg.get("debug", False))

    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    _safe_update(
        "settings-label-run-history",
        _setup_toggle_text(
            run_history_enabled,
            enabled_detail="Runs are saved",
            disabled_detail="Runs are not saved",
        ),
    )
    _safe_update(
        "settings-label-run-history-limit",
        _setup_value_text(str(run_history_limit), f"Keep last {run_history_limit} runs"),
    )
    _safe_update(
        "settings-label-debug",
        _setup_toggle_text(
            debug,
            enabled_detail="Verbose logging",
            disabled_detail="Standard logging",
        ),
    )
    updates_enabled = bool(_section_value(self, "updates", "enabled", True))
    _safe_update(
        "settings-label-updates",
        _setup_toggle_text(
            updates_enabled,
            enabled_detail="Checks PyPI daily",
            disabled_detail="Release checks are off",
        ),
    )
    status = self._update_status
    if status is None:
        update_primary = "Not checked yet"
    elif status.error:
        update_primary = "Last check failed"
    elif status.latest_version is None:
        update_primary = f"SattLint {status.current_version}"
    elif status.update_available:
        update_primary = f"{status.latest_version} available"
    else:
        update_primary = "Up to date"
    update_secondary = "PyPI release check"
    if status is not None and status.checked_at is not None:
        update_secondary = time.strftime("Checked %m-%d %H:%M", time.localtime(status.checked_at))
    _safe_update(
        "settings-label-update-status",
        _setup_value_text(update_primary, update_secondary),
    )
    _safe_update(
        "settings-label-output-retention",
        _setup_value_text(f"{retention} lines", "Run log cap"),
    )


def _settings_note_text(self: _SettingsHost) -> str:
    return (
        "App-level settings are saved automatically to your user config (config.toml) and apply to every "
        "configuration. Configuration settings stay in the Configuration Settings view and are saved automatically."
    )


def _mark_settings_changed(self: _SettingsHost, message: str) -> None:
    for key in ("debug", "run_history", "output", "review", "updates"):
        if key in self._cfg:
            self._app_only_cfg[key] = self._cfg[key]
    app_analysis = self._app_only_cfg.get("analysis")
    ceilings = (
        {
            key: value
            for key in _CEILING_KEYS
            if isinstance((value := app_analysis.get(key)), int) and not isinstance(value, bool)
        }
        if is_str_keyed_dict(app_analysis)
        else {}
    )
    failure_message: str | None = None
    try:
        config_module.save_app_settings(config_module.get_config_path(), self._app_only_cfg)
        if ceilings:
            config_module.save_app_analysis_ceilings(config_module.get_config_path(), ceilings)
    except (OSError, ValueError) as exc:
        self._app_settings_unsaved = True
        failure_message = f"App settings could not be saved: {exc}"
        self._report_error("Save failed", failure_message)
    else:
        self._app_settings_unsaved = False
    self._advance_project_generation()
    self._refresh_project_scan()
    self._apply_output_retention()
    self._refresh_summary()
    self._refresh_view()
    self._set_active_action(None)
    self._refresh_shell_state()
    if failure_message is None:
        self._schedule_project_prewarm()
        self.set_status(message, "success")
    else:
        self.set_status(failure_message, "warning")


def _apply_output_retention(self: _SettingsHost) -> None:
    """Trim the live session output after the retention setting changed."""
    if not self.children:
        return
    try:
        output_widget = self.query_one("#output", _SessionOutputLog)
    except (NoMatches, WrongType):
        return
    if self._trim_session_output_lines():
        self._rebuild_output_widget(output_widget)


def _toggle_app_section_flag(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    section = _section_table(self._cfg, key)
    section[subkey] = not bool(section.get(subkey, False))
    self._mark_settings_changed(f"Updated {label}.")


def _toggle_app_debug(self: _SettingsHost) -> None:
    self._cfg["debug"] = not bool(self._cfg.get("debug", False))
    self._mark_settings_changed("Updated debug logging.")


def _toggle_update_checks(self: _SettingsHost) -> None:
    updates = _section_table(self._cfg, "updates")
    updates["enabled"] = not bool(updates.get("enabled", True))
    self._mark_settings_changed("Updated release update checks.")


def _check_for_updates_now(self: _SettingsHost) -> None:
    self.set_status("Checking PyPI for a newer SattLint release.", "info")
    self._start_update_check(force=True)


def _prompt_app_int(self: _SettingsHost, key: str, subkey: str, *, label: str) -> None:
    if self._active_request is not None:
        return
    current = _section_value(self, key, subkey, "")
    request = InteractionRequest(
        kind="prompt",
        numeric=True,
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
            numeric=True,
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


class _TextualSettingsMixin:
    """Provides the app-level Settings view editing behavior."""

    _refresh_settings_labels = _refresh_settings_labels
    _settings_note_text = _settings_note_text
    _refresh_string_capacity_labels = _refresh_string_capacity_labels
    _ensure_string_capacity_editor = _ensure_string_capacity_editor
    _prompt_string_capacity = _prompt_string_capacity
    _handle_string_capacity_button = _handle_string_capacity_button
    _refresh_input_limit_labels = _refresh_input_limit_labels
    _ensure_input_limits_editor = _ensure_input_limits_editor
    _prompt_input_limit = _prompt_input_limit
    _handle_input_limit_button = _handle_input_limit_button
    _ensure_analysis_settings_editor = _ensure_analysis_settings_editor
    _ensure_layout_settings_editor = _ensure_layout_settings_editor
    _ensure_ceiling_editor = _ensure_ceiling_editor
    _refresh_analysis_setting_labels = _refresh_analysis_setting_labels
    _refresh_ceiling_labels = _refresh_ceiling_labels
    _handle_analysis_setting_button = _handle_analysis_setting_button
    _prompt_analysis_setting = _prompt_analysis_setting
    _prompt_unsafe_default_tokens = _prompt_unsafe_default_tokens
    _prompt_ceiling = _prompt_ceiling
    _mark_settings_changed = _mark_settings_changed
    _apply_output_retention = _apply_output_retention
    _toggle_app_section_flag = _toggle_app_section_flag
    _toggle_app_debug = _toggle_app_debug
    _toggle_update_checks = _toggle_update_checks
    _check_for_updates_now = _check_for_updates_now
    _prompt_app_int = _prompt_app_int
    _prompt_app_int_async = _prompt_app_int_async
    _queue_app_int_prompt = _queue_app_int_prompt
    _prompt_app_text = _prompt_app_text
    _prompt_app_text_async = _prompt_app_text_async
    _queue_app_text_prompt = _queue_app_text_prompt


__all__ = ["_TextualSettingsMixin"]
