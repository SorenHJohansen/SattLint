# pyright: reportPrivateUsage=false
# The UI modules share private helpers by design, and the Setup mixin assigns
# these free functions into the app class instead of calling them here.

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from ..config.types import ConfigDict
from ._app_textual_shared import (
    InteractionRequest,
    _InteractionResponse,
    _MenuOption,
    _stringify_list_values,
    _stringify_value,
)


class _SetupActionHost(Protocol):
    """The app state and seams the Setup inline-edit helpers act on."""

    _active_request: InteractionRequest | None
    _active_view: str
    _busy: bool
    _cfg: ConfigDict
    _setup_candidate_index: int

    @property
    def _dirty(self) -> bool: ...

    @_dirty.setter
    def _dirty(self, value: bool) -> None: ...

    def present_request(
        self,
        request: InteractionRequest,
        on_response_fn: Callable[[_InteractionResponse], None] | None = None,
    ) -> None: ...

    def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
    def _refresh_summary(self) -> None: ...
    def _refresh_view(self) -> None: ...
    def _set_active_action(self, action_id: str | None) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _replace_setup_list_value(
        self,
        field_key: str,
        values: list[str],
        *,
        message: str,
        reset_candidate_selection: bool = False,
    ) -> None: ...


def _prompt_setup_value(self: _SetupActionHost, field_key: str, *, label: str, is_list: bool = False) -> None:
    if self._active_request is not None:
        return

    current_value = self._cfg.get(field_key)
    default_text = "\n".join(_stringify_list_values(current_value)) if is_list else _stringify_value(current_value)
    message = (
        f"Enter one folder per line for {label}. Leave blank to clear the list."
        if is_list
        else f"Enter a new folder path for {label}."
    )
    request = InteractionRequest(kind="prompt", message=message, default=default_text)

    def _apply_response(response: _InteractionResponse) -> None:
        raw_value = str(response or "")
        if is_list:
            updated_values = [part.strip() for part in raw_value.splitlines() if part.strip()]
            if _stringify_list_values(self._cfg.get(field_key)) == tuple(updated_values):
                return
            invalid = [value for value in updated_values if not Path(value).expanduser().is_dir()]
            if invalid:
                self._report_error("Invalid folder", f"These folders do not exist: {', '.join(invalid)}")
                return
            self._cfg[field_key] = updated_values
        else:
            updated_value = raw_value.strip()
            if self._cfg.get(field_key) == updated_value:
                return
            if updated_value and not Path(updated_value).expanduser().is_dir():
                self._report_error("Invalid folder", f"'{updated_value}' is not an existing folder.")
                return
            self._cfg[field_key] = updated_value
        persisted = bool(self._persist_project())
        self._dirty = self._dirty or not persisted
        self._setup_candidate_index = 0
        self._refresh_summary()
        self._refresh_view()
        self._set_active_action(None)
        self._refresh_shell_state()
        self.set_status(f"Updated {label} from the Setup view.", "success")

    self.present_request(request, on_response_fn=_apply_response)


def _remove_other_lib_dir(self: _SetupActionHost) -> None:
    if self._active_request is not None:
        return
    entries = _stringify_list_values(self._cfg.get("other_lib_dirs"))
    if not entries:
        self.set_status("No extra library folders are configured to remove.", "warning")
        return
    options = tuple(
        _MenuOption(key=str(index), label=value, description="") for index, value in enumerate(entries, start=1)
    )
    request = InteractionRequest(
        kind="menu",
        title="Remove extra library folder",
        message="Choose which extra library folder to remove.",
        options=options,
    )

    def _apply_response(response: _InteractionResponse) -> None:
        if response is None:
            return
        try:
            selected_index = int(str(response)) - 1
        except (TypeError, ValueError):
            return
        if not (0 <= selected_index < len(entries)):
            return
        removed = entries[selected_index]
        updated = [value for index, value in enumerate(entries) if index != selected_index]
        self._replace_setup_list_value(
            "other_lib_dirs",
            updated,
            message=f"Removed extra library folder '{removed}' from the Setup view.",
            reset_candidate_selection=True,
        )

    self.present_request(request, on_response_fn=_apply_response)


def _activate_view(self: _SetupActionHost, view_name: str) -> None:
    self._active_view = view_name
    self._refresh_view()
    # A view switch during a run must not forget the action that is still
    # running; the Analyze note and the Run log spinner read it.
    if not self._busy:
        self._set_active_action(None)
    self._refresh_summary()
    self._refresh_shell_state()


__all__ = [
    "_activate_view",
    "_prompt_setup_value",
    "_remove_other_lib_dir",
]
