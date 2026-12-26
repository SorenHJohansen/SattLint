# pyright: reportPrivateUsage=false
# The UI modules share private setup helpers and widget classes by design, and
# the Setup mixin assigns these module-level functions as class attributes
# instead of calling them.

"""Setup target selection, directory linking, and help entry points."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar

from rich.text import Text
from textual.css.query import NoMatches, WrongType
from textual.widgets import Button, ListItem, ListView

from ..__version__ import __version__ as _sattlint_version
from ..assets import sqhj_banner
from ..config.types import ConfigDict
from ..core.syntax import CodeMode, code_ext_candidates, deps_ext_candidates, normalize_code_mode
from ..runs import RunSummary
from ..utils.casefolding import identifier_key
from ..utils.terminal_text import sanitize_terminal_label
from ._app_textual_setup_display import (
    _setup_mode_text,
    _setup_other_dirs_text,
    _setup_path_text,
)
from ._app_textual_shared import (
    APP_SHELL_BINDINGS,
    _CompatStatic,
    _config_directory_paths,
    _SetupTargetCandidate,
    _stringify_list_values,
    _stringify_value,
)
from ._app_textual_widgets import _FileBrowserScreen, _HelpScreen

_QueryResult = TypeVar("_QueryResult")

if TYPE_CHECKING:
    from textual.screen import Screen


class _SetupTargetsHost(Protocol):
    """The app state and seams the Setup target helpers act on."""

    _cfg: ConfigDict
    _setup_candidate_index: int
    _setup_target_names_list: list[str]
    _selected_configured_target: str | None
    _results_run_summaries: list[RunSummary]
    _results_tree_run_id: str | None
    _get_help_text_fn: Callable[[ConfigDict], str] | None

    @property
    def _dirty(self) -> bool: ...

    @_dirty.setter
    def _dirty(self, value: bool) -> None: ...

    def _configured_target_names(self) -> tuple[str, ...]: ...
    def _setup_candidates(self) -> tuple[_SetupTargetCandidate, ...]: ...
    def _selected_setup_candidate(self) -> _SetupTargetCandidate | None: ...
    def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
    def _refresh_project_scan(self) -> None: ...
    def _refresh_summary(self) -> None: ...
    def _refresh_view(self) -> None: ...
    def _set_active_action(self, action_id: str | None) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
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
    def _add_target_from_path(self, selected_path: Path) -> None: ...
    def _prompt_setup_value(self, field_key: str, *, label: str, is_list: bool = False) -> None: ...
    def _apply_setup_dir_choice(
        self,
        field_key: str,
        selected_path: Path,
        *,
        label: str,
        is_list: bool,
    ) -> None: ...
    def _open_raw_file_browser(self) -> None: ...
    def _show_help_modal(self, help_text: str) -> None: ...
    def _request_results_run_selection(self, run_id: str) -> None: ...
    def _plugins_select_index(self, index: int | None) -> None: ...
    def _setup_has_targets(self) -> bool: ...
    def query_one(self, selector: str, expect_type: type[_QueryResult]) -> _QueryResult: ...
    def push_screen[ScreenResultT](
        self, screen: Screen[ScreenResultT], callback: Callable[[ScreenResultT | None], None] | None = None
    ) -> None: ...


def _is_target_configured(self: _SetupTargetsHost, target_name: str) -> bool:
    return any(identifier_key(existing) == identifier_key(target_name) for existing in self._configured_target_names())


def _set_setup_candidate_by_name(self: _SetupTargetsHost, target_name: str) -> None:
    for index, candidate in enumerate(self._setup_candidates()):
        if identifier_key(candidate.name) == identifier_key(target_name):
            self._setup_candidate_index = index
            return


def _mark_setup_changed(self: _SetupTargetsHost, message: str, *, reset_candidate_selection: bool = False) -> None:
    persisted = bool(self._persist_project())
    self._refresh_project_scan()
    if reset_candidate_selection:
        self._setup_candidate_index = 0
    self._dirty = self._dirty or not persisted
    self._refresh_summary()
    self._refresh_view()
    self._set_active_action(None)
    self._refresh_shell_state()
    if persisted:
        self.set_status(message, "success")
    else:
        self.set_status("Configuration could not be saved. The change stays in memory.", "warning")


def _replace_setup_list_value(
    self: _SetupTargetsHost,
    field_key: str,
    values: list[str],
    *,
    message: str,
    reset_candidate_selection: bool = False,
) -> None:
    if _stringify_list_values(self._cfg.get(field_key)) == tuple(values):
        return
    self._cfg[field_key] = list(values)
    self._mark_setup_changed(message, reset_candidate_selection=reset_candidate_selection)


def _setup_note_text(self: _SetupTargetsHost) -> str:
    return (
        "Click a target in the list to select it, then use Remove to delete it. "
        "Use Add to browse for a new target. Settings on the right update immediately."
    )


def _refresh_setup_target_list(self: _SetupTargetsHost) -> None:
    try:
        lv: ListView = self.query_one("#setup-target-listview", ListView)
    except (NoMatches, WrongType):
        return

    configured_targets = list(self._configured_target_names())
    if self._selected_configured_target is not None and not any(
        identifier_key(t) == identifier_key(self._selected_configured_target) for t in configured_targets
    ):
        self._selected_configured_target = None

    self._setup_target_names_list = configured_targets

    highlight_index: int | None = None
    if self._selected_configured_target is not None:
        selected_key = identifier_key(self._selected_configured_target)
        highlight_index = next(
            (index for index, name in enumerate(configured_targets) if identifier_key(name) == selected_key),
            None,
        )

    display_targets = [sanitize_terminal_label(target) for target in configured_targets]
    existing_labels = [
        str(getattr(next(iter(child.children), _CompatStatic("")), "renderable", "")) for child in lv.children
    ]
    if existing_labels != display_targets:
        lv.clear()
        for index, target in enumerate(display_targets):
            item = ListItem(_CompatStatic(target))
            if index == highlight_index:
                # ``ListView.clear`` posts a highlight reset; marking the item
                # at creation keeps the selection visible even when the reset
                # is processed after the rebuild.
                item.set_class(True, "-highlight")
            lv.append(item)
        if highlight_index is not None:
            _apply_setup_target_index(self, lv, highlight_index)
            lv.call_after_refresh(_apply_setup_target_index, self, lv, highlight_index)
    elif highlight_index is not None:
        lv.index = highlight_index

    has_selection = self._selected_configured_target is not None and bool(configured_targets)
    with suppress(NoMatches, WrongType):
        self.query_one("#setup-target-remove", Button).disabled = not has_selection


def _apply_setup_target_index(self: _SetupTargetsHost, list_view: ListView, index: int) -> None:
    """Restore the highlight after a rebuilt list has mounted its items."""
    if not (0 <= index < len(list_view.children)):
        return
    list_view.index = index
    if index < len(self._setup_target_names_list):
        self._selected_configured_target = self._setup_target_names_list[index]
    with suppress(NoMatches, WrongType):
        self.query_one("#setup-target-remove", Button).disabled = False


def _selected_setup_target_index(self: _SetupTargetsHost) -> int | None:
    if self._selected_configured_target is None:
        return None
    for index, name in enumerate(self._setup_target_names_list):
        if identifier_key(name) == identifier_key(self._selected_configured_target):
            return index
    return None


def _refresh_setup_settings_labels(self: _SetupTargetsHost) -> None:
    program_dir = _stringify_value(self._cfg.get("program_dir", ""))
    abb_dir = _stringify_value(self._cfg.get("ABB_lib_dir", ""))
    other_dirs = self._cfg.get("other_lib_dirs", [])
    icf_dir = _stringify_value(self._cfg.get("icf_dir", ""))
    mode = _stringify_value(self._cfg.get("mode", "official")) or "official"

    def _safe_update(widget_id: str, text: str | Text) -> None:
        with suppress(NoMatches, WrongType):
            self.query_one(f"#{widget_id}", _CompatStatic).update(text)

    _safe_update("setup-label-program-dir", _setup_path_text(program_dir))
    _safe_update("setup-label-abb-dir", _setup_path_text(abb_dir))
    _safe_update("setup-label-other-dirs", _setup_other_dirs_text(other_dirs))
    _safe_update("setup-label-icf-dir", _setup_path_text(icf_dir))
    _safe_update("setup-label-mode", _setup_mode_text(mode))


def on_list_view_highlighted(self: _SetupTargetsHost, event: ListView.Highlighted) -> None:
    lv = event.list_view
    if lv.id == "results-runs-list":
        on_results_runs_list_highlighted(self, event)
        return
    if lv.id == "plugins-listview":
        self._plugins_select_index(lv.index)
        return
    if lv.id != "setup-target-listview":
        return
    index = lv.index
    if index is not None and 0 <= index < len(self._setup_target_names_list):
        self._selected_configured_target = self._setup_target_names_list[index]
    elif len(lv.children):
        # An empty highlight while items are mounted is the queued reset that
        # ``ListView.clear`` posts during a rebuild. Restore the selected row
        # instead of treating it as a real deselection.
        restored = _selected_setup_target_index(self)
        if restored is not None and restored != index:
            lv.index = restored
            return
    else:
        self._selected_configured_target = None
    has_selection = self._selected_configured_target is not None
    with suppress(NoMatches, WrongType):
        self.query_one("#setup-target-remove", Button).disabled = not has_selection or not bool(
            self._configured_target_names()
        )


def on_results_runs_list_highlighted(self: _SetupTargetsHost, event: ListView.Highlighted) -> None:
    # A refresh can move the highlight while the list is not focused. Only a
    # focused list reflects the user's choice, so a programmatic highlight must
    # not start a load or clear the delete-next failure suppression.
    if not bool(getattr(event.list_view, "has_focus", True)):
        return
    index = event.list_view.index
    summaries = self._results_run_summaries
    if not isinstance(index, int) or not (0 <= index < len(summaries)):
        return
    summary = summaries[index]
    if summary.run_id == self._results_tree_run_id:
        return
    self._request_results_run_selection(summary.run_id)


def _add_selected_setup_target(self: _SetupTargetsHost, target_name: str | None = None) -> None:
    if target_name is not None:
        self._set_setup_candidate_by_name(target_name)
    candidate = self._selected_setup_candidate()
    if candidate is None:
        self.set_status("No discovered target is available to add from the Setup view.", "warning")
        return
    if target_name is not None and identifier_key(candidate.name) != identifier_key(target_name):
        self.set_status(f"Target '{target_name}' is not currently discovered in the Setup view.", "warning")
        return

    target_values = list(_stringify_list_values(self._cfg.get("analyzed_programs_and_libraries")))
    if any(identifier_key(existing) == identifier_key(candidate.name) for existing in target_values):
        self.set_status(f"Target '{candidate.name}' is already configured.", "warning")
        return
    if not candidate.available:
        self.set_status(
            f"Target '{candidate.name}' is not available for the current mode '{self._cfg.get('mode', 'official')}'.",
            "warning",
        )
        return

    self._replace_setup_list_value(
        "analyzed_programs_and_libraries",
        [*target_values, candidate.name],
        message=f"Added analysis target '{candidate.name}' from the Setup view.",
    )


def _remove_selected_setup_target(self: _SetupTargetsHost, target_name: str | None = None) -> None:
    candidate = self._selected_setup_candidate()
    selected_name = target_name or (candidate.name if candidate is not None else None)
    if selected_name is None:
        self.set_status("No discovered target is selected in the Setup view.", "warning")
        return

    if target_name is not None:
        self._set_setup_candidate_by_name(target_name)

    target_values = list(_stringify_list_values(self._cfg.get("analyzed_programs_and_libraries")))

    remove_index = next(
        (
            index
            for index, existing in enumerate(target_values)
            if identifier_key(existing) == identifier_key(selected_name)
        ),
        None,
    )
    if remove_index is None:
        self.set_status(f"Target '{selected_name}' is not currently configured.", "warning")
        return

    updated_targets = list(target_values)
    removed_name = updated_targets.pop(remove_index)
    self._selected_configured_target = None
    self._replace_setup_list_value(
        "analyzed_programs_and_libraries",
        updated_targets,
        message=f"Removed analysis target '{removed_name}' from the Setup view.",
    )


def _add_target_from_path(self: _SetupTargetsHost, selected_path: Path) -> None:
    if selected_path.is_dir():
        target_dir = selected_path
        stem: str | None = None
    else:
        target_dir = selected_path.parent
        stem = selected_path.stem

    target_values = list(_stringify_list_values(self._cfg.get("analyzed_programs_and_libraries")))
    if stem is not None and any(identifier_key(existing) == identifier_key(stem) for existing in target_values):
        self.set_status(f"Target '{stem}' is already configured.", "warning")
        return

    configured_dirs = {d.resolve() for d in _config_directory_paths(self._cfg)}
    directory_changed = target_dir.resolve() not in configured_dirs
    if directory_changed:
        other_dirs = list(_stringify_list_values(self._cfg.get("other_lib_dirs")))
        self._cfg["other_lib_dirs"] = [*other_dirs, str(target_dir)]

    if stem is not None:
        self._replace_setup_list_value(
            "analyzed_programs_and_libraries",
            [*target_values, stem],
            message=f"Added '{stem}' as analysis target from file browser.",
        )
        return
    if directory_changed:
        self._mark_setup_changed("Updated directory configuration from file browser.", reset_candidate_selection=True)
        return
    self.set_status(f"'{target_dir}' is already one of the configured folders.", "info")


def _open_file_browser(self: _SetupTargetsHost) -> None:
    self._open_raw_file_browser()


def _open_raw_file_browser(self: _SetupTargetsHost) -> None:
    start_paths: list[Path] = []
    seen: set[Path] = set()
    program_dir = _stringify_value(self._cfg.get("program_dir", "")).strip()
    if program_dir:
        p = Path(program_dir)
        if p.exists() and p not in seen:
            start_paths.append(p)
            seen.add(p)
    for raw_dir in _stringify_list_values(self._cfg.get("other_lib_dirs")):
        ds = raw_dir.strip()
        p = Path(ds)
        if p.exists() and p not in seen:
            start_paths.append(p)
            seen.add(p)
    if not start_paths:
        start_paths = [Path.home()]

    mode = normalize_code_mode(str(self._cfg.get("mode", "official")).strip().casefold()) or CodeMode.OFFICIAL
    suffixes = (*code_ext_candidates(mode), *deps_ext_candidates(mode))

    def _on_browser_result(result: Path | str | None) -> None:
        if isinstance(result, Path):
            self._add_target_from_path(result)

    self.push_screen(
        _FileBrowserScreen(start_paths=start_paths, file_suffixes=suffixes, show_stem=True),
        _on_browser_result,
    )


def _open_dir_picker(self: _SetupTargetsHost, field_key: str, *, label: str, is_list: bool = False) -> None:
    start_paths: list[Path] = []
    if is_list:
        for text in _stringify_list_values(self._cfg.get(field_key)):
            p = Path(text)
            if p.exists() and p.is_dir():
                start_paths.append(p)
    else:
        current = _stringify_value(self._cfg.get(field_key, "")).strip()
        if current:
            p = Path(current)
            if p.exists() and p.is_dir():
                start_paths.append(p)
    if not start_paths:
        start_paths = [Path.home()]

    def _on_dir_result(result: Path | str | None) -> None:
        if isinstance(result, Path):
            self._apply_setup_dir_choice(field_key, result, label=label, is_list=is_list)

    self.push_screen(_FileBrowserScreen(start_paths=start_paths, directory_only=True), _on_dir_result)


def _apply_setup_dir_choice(
    self: _SetupTargetsHost,
    field_key: str,
    selected_path: Path,
    *,
    label: str,
    is_list: bool,
) -> None:
    if is_list:
        values = list(_stringify_list_values(self._cfg.get(field_key)))
        self._cfg[field_key] = [*values, str(selected_path)]
    else:
        new_value = str(selected_path)
        if self._cfg.get(field_key) == new_value:
            return
        self._cfg[field_key] = new_value
    persisted = bool(self._persist_project())
    self._dirty = self._dirty or not persisted
    self._setup_candidate_index = 0
    self._refresh_summary()
    self._refresh_view()
    self._set_active_action(None)
    self._refresh_shell_state()
    if persisted:
        self.set_status(f"Updated {label} from the Setup view.", "success")
    else:
        self.set_status("Configuration could not be saved. The change stays in memory.", "warning")


def _open_help_popup(self: _SetupTargetsHost) -> None:
    get_help_text_fn = getattr(self, "_get_help_text_fn", None)
    if not callable(get_help_text_fn):
        help_text = "No help content available."
    else:
        help_text = str(get_help_text_fn(self._cfg)).strip() or "No help content available."

    shortcut_lines = ["Keyboard Shortcuts", "=" * 18, ""]
    for key, _action_name, description in (("f1", "show_help", "Help"), *APP_SHELL_BINDINGS):
        shortcut_lines.append(f"  {key:20s}  {description}")

    about_lines = [
        "About SattLint",
        "=" * 14,
        "",
        "SattLint — parser, analyzer, editor-facade, and repo-audit",
        "toolchain for the SattLine language.",
        "",
        f"Version: {_sattlint_version}",
    ]

    help_text = (
        f"{help_text}\n\n"
        + "\n".join(shortcut_lines)
        + "\n\n"
        + "\n".join(about_lines)
        + "\n\n"
        + "Made by:"
        + "\n\n"
        + sqhj_banner()
    )
    self._show_help_modal(help_text)


def _show_help_modal(self: _SetupTargetsHost, help_text: str) -> None:
    self.push_screen(_HelpScreen(help_text=help_text))


def _toggle_setup_mode(self: _SetupTargetsHost) -> None:
    current_mode = _stringify_value(self._cfg.get("mode", "official")).strip().casefold()
    self._cfg["mode"] = "draft" if current_mode == "official" else "official"
    self._mark_setup_changed("Updated mode from the Setup view.", reset_candidate_selection=True)


def _setup_has_targets(self: _SetupTargetsHost) -> bool:
    return bool(self._configured_target_names())


def _targets_action_allowed(self: _SetupTargetsHost, action_text: str) -> bool:
    if self._setup_has_targets():
        return True
    self.set_status(f"No configured analysis targets are available for {action_text}.", "warning")
    return False


__all__ = [
    "_SetupTargetsHost",
    "_add_selected_setup_target",
    "_add_target_from_path",
    "_apply_setup_dir_choice",
    "_apply_setup_target_index",
    "_is_target_configured",
    "_mark_setup_changed",
    "_open_dir_picker",
    "_open_file_browser",
    "_open_help_popup",
    "_open_raw_file_browser",
    "_refresh_setup_settings_labels",
    "_refresh_setup_target_list",
    "_remove_selected_setup_target",
    "_replace_setup_list_value",
    "_selected_setup_target_index",
    "_set_setup_candidate_by_name",
    "_setup_has_targets",
    "_setup_note_text",
    "_show_help_modal",
    "_targets_action_allowed",
    "_toggle_setup_mode",
    "on_list_view_highlighted",
    "on_results_runs_list_highlighted",
]
