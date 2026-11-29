from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

try:
    from textual._context import NoActiveAppError as _NoActiveAppError  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional dependency path
    _NoActiveAppError = RuntimeError

try:
    from textual.widgets._directory_tree import DirEntry as _DirEntry  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - optional dependency path
    _DirEntry = None

from ..project.io import SLPROJ_FILENAME as _SLPROJ_FILENAME
from ..utils.casefolding import casefold_key, identifier_key
from ._app_textual_shared import (
    _TEXTUAL_APP,
    _TEXTUAL_BUTTON,
    _TEXTUAL_COMPOSE_RESULT,
    _TEXTUAL_DIRECTORY_TREE,
    _TEXTUAL_HORIZONTAL,
    _TEXTUAL_INPUT,
    _TEXTUAL_LIST_ITEM,
    _TEXTUAL_LIST_VIEW,
    _TEXTUAL_MODAL_SCREEN,
    _TEXTUAL_STATIC,
    _TEXTUAL_VERTICAL,
    _TEXTUAL_VERTICAL_SCROLL,
    InteractionRequest,
    _menu_option_keys,
    _query_required,
    advance_menu_choice_buffer,
    interaction_ledger_text,
)

_LOGGER = logging.getLogger(__name__)


def _configuration_file_sort_key(path: Path) -> str:
    """Order configuration picker rows by their displayed file label.

    A configuration file name is an ordinary file-system label, not a SattLine
    name, so it folds as text rather than by the language identity rule.
    """
    label = path.name
    return casefold_key(label)


@dataclass(frozen=True)
class _AstRefreshModalResult:
    ok: bool
    output: str


if _TEXTUAL_APP is not None:

    class _InteractionPaneImpl(_TEXTUAL_VERTICAL):
        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [
            ("enter", "submit_or_activate", "Select"),
            ("escape", "cancel_or_back", "Back"),
            ("backspace", "erase_choice", "Erase"),
            ("tab", "focus_next_control", "Next"),
            ("shift+tab", "focus_previous_control", "Prev"),
        ]

        def __init__(self, request: InteractionRequest, *, submit_response_fn: Any) -> None:
            super().__init__()
            self._request = request
            self._submit_response_fn = submit_response_fn
            self._choice_buffer = ""

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="interaction-screen"), _TEXTUAL_VERTICAL(id="interaction-dialog"):
                if self._request.title:
                    yield _TEXTUAL_STATIC(self._request.title, id="interaction-title")
                if self._request.intro:
                    yield _TEXTUAL_STATIC(self._request.intro, id="interaction-intro")
                if self._request.note:
                    yield _TEXTUAL_STATIC(self._request.note, id="interaction-note")
                if self._request.message:
                    yield _TEXTUAL_STATIC(self._request.message, id="interaction-message")
                yield _TEXTUAL_STATIC("", id="interaction-ledger")

                if self._request.kind == "menu":
                    if self._request.options:
                        with _TEXTUAL_VERTICAL(id="interaction-options"):
                            for option in self._request.options:
                                label = f"{getattr(option, 'key', '')}) {getattr(option, 'label', '')}".strip()
                                description = getattr(option, "description", "")
                                if description:
                                    label = f"{label} - {description}"
                                yield _TEXTUAL_BUTTON(
                                    label,
                                    id=f"option-{getattr(option, 'key', '')}",
                                    classes="raised-button menu-button",
                                )
                    else:
                        # A menu with nothing to choose still needs a control to
                        # leave, or the pane cannot mount.
                        yield _TEXTUAL_STATIC("No options are available.", id="interaction-empty")
                        yield _TEXTUAL_BUTTON("Continue", id="continue", classes="raised-button dialog-button")
                elif self._request.kind == "prompt":
                    yield _TEXTUAL_INPUT(value=self._request.default or "", id="interaction-input")
                    with _TEXTUAL_HORIZONTAL(id="interaction-actions"):
                        yield _TEXTUAL_BUTTON("Submit", id="submit", classes="raised-button dialog-button")
                        yield _TEXTUAL_BUTTON("Cancel", id="cancel", classes="raised-button dialog-button")
                elif self._request.kind == "confirm":
                    with _TEXTUAL_HORIZONTAL(id="interaction-actions"):
                        yield _TEXTUAL_BUTTON("Yes", id="yes", classes="raised-button dialog-button")
                        yield _TEXTUAL_BUTTON("No", id="no", classes="raised-button dialog-button")
                else:
                    yield _TEXTUAL_BUTTON("Continue", id="continue", classes="raised-button dialog-button")

        def on_mount(self) -> None:
            self._refresh_ledger()
            if self._request.kind == "prompt":
                self.query_one("#interaction-input", _TEXTUAL_INPUT).focus()
                return
            if self._request.kind == "menu" and self._request.options:
                first_key = getattr(self._request.options[0], "key", "")
                self.query_one(f"#option-{first_key}", _TEXTUAL_BUTTON).focus()
                return
            default_button_id = "yes" if self._request.kind == "confirm" else "continue"
            self.query_one(f"#{default_button_id}", _TEXTUAL_BUTTON).focus()

        def _refresh_ledger(self) -> None:
            self.query_one("#interaction-ledger", _TEXTUAL_STATIC).update(
                interaction_ledger_text(self._request, self._choice_buffer)
            )

        def _focus_matching_option(self, choice_prefix: str) -> None:
            if self._request.kind != "menu" or not choice_prefix:
                return
            for option_key in _menu_option_keys(self._request.options):
                if option_key.startswith(choice_prefix):
                    self.query_one(f"#option-{option_key}", _TEXTUAL_BUTTON).focus()
                    return

        def _focused_menu_choice(self) -> str | None:
            focused = getattr(getattr(self, "app", None), "focused", None)
            focused_id = getattr(focused, "id", None)
            if isinstance(focused_id, str) and focused_id.startswith("option-"):
                return focused_id.removeprefix("option-")
            return None

        def _submit_response(self, response: object, *, cancelled: bool = False) -> None:
            self._request.cancelled = cancelled
            self._submit_response_fn(response)

        def _submit_current_request(self) -> None:
            if self._request.kind == "menu":
                option_keys = _menu_option_keys(self._request.options)
                if self._choice_buffer in option_keys:
                    self._submit_response(self._choice_buffer)
                    return
                focused_choice = self._focused_menu_choice()
                if focused_choice is not None:
                    self._submit_response(focused_choice)
                return
            if self._request.kind == "prompt":
                self._submit_response(self.query_one("#interaction-input", _TEXTUAL_INPUT).value)
                return
            if self._request.kind == "confirm":
                focused = getattr(getattr(self, "app", None), "focused", None)
                focused_id = getattr(focused, "id", None)
                self._submit_response(focused_id == "yes")
                return
            self._submit_response(None)

        def _cancel_current_request(self) -> None:
            if self._request.kind == "menu":
                option_keys = _menu_option_keys(self._request.options)
                if "b" in option_keys:
                    self._submit_response("b", cancelled=True)
                    return
                self._submit_response(None, cancelled=True)
                return
            if self._request.kind == "prompt":
                self._submit_response(self._request.default, cancelled=True)
                return
            if self._request.kind == "confirm":
                self._submit_response(False, cancelled=True)
                return
            self._submit_response(None, cancelled=True)

        def action_submit_or_activate(self) -> None:
            self._submit_current_request()

        def action_cancel_or_back(self) -> None:
            self._cancel_current_request()

        def action_erase_choice(self) -> None:
            if self._request.kind != "menu" or not self._choice_buffer:
                return
            self._choice_buffer = self._choice_buffer[:-1]
            self._focus_matching_option(self._choice_buffer)
            self._refresh_ledger()

        def action_focus_next_control(self) -> None:
            self.focus_next()

        def action_focus_previous_control(self) -> None:
            self.focus_previous()

        def on_key(self, event: Any) -> None:
            if self._request.kind == "menu":
                key = getattr(event, "key", "")
                if isinstance(key, str) and len(key) == 1 and key.isprintable():
                    self._choice_buffer, resolved_choice = advance_menu_choice_buffer(
                        self._choice_buffer,
                        key,
                        _menu_option_keys(self._request.options),
                    )
                    self._focus_matching_option(self._choice_buffer)
                    self._refresh_ledger()
                    if resolved_choice is not None:
                        self._submit_response(resolved_choice)
                    event.stop()
                    return

            if self._request.kind == "confirm":
                key = getattr(event, "key", "")
                if key in {"y", "Y"}:
                    self._submit_response(True)
                    event.stop()
                elif key in {"n", "N"}:
                    self._submit_response(False)
                    event.stop()

        def on_button_pressed(self, event: Any) -> None:
            button_id = event.button.id or ""
            if self._request.kind == "menu" and button_id.startswith("option-"):
                self._submit_response(button_id.removeprefix("option-"))
                return
            if self._request.kind == "prompt":
                if button_id == "submit":
                    self._submit_response(self.query_one("#interaction-input", _TEXTUAL_INPUT).value)
                    return
                if button_id == "cancel":
                    self._submit_response(self._request.default)
                    return
            if self._request.kind == "confirm":
                self._submit_response(button_id == "yes")
                return
            self._submit_response(None)

        def on_input_submitted(self, event: Any) -> None:
            if self._request.kind == "prompt":
                self._submit_response(event.value)

    class _HelpScreenImpl(_TEXTUAL_MODAL_SCREEN):
        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "dismiss_help", "Close")]

        def __init__(self, *, help_text: str) -> None:
            super().__init__()
            self._help_text = help_text

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="help-dialog"):
                yield _TEXTUAL_STATIC("Help & Guide", id="help-dialog-title")
                with _TEXTUAL_VERTICAL(id="help-dialog-body"):
                    yield _TEXTUAL_STATIC(self._help_text, id="help-dialog-body-text")
                with _TEXTUAL_HORIZONTAL(id="help-dialog-actions"):
                    yield _TEXTUAL_BUTTON("Close guide", id="help-dialog-close", classes="raised-button")

        def on_button_pressed(self, event: Any) -> None:
            button_id = getattr(event.button, "id", "") or ""
            if button_id == "help-dialog-close":
                self.dismiss(None)

        def action_dismiss_help(self) -> None:
            self.dismiss(None)

    class _ErrorScreenImpl(_TEXTUAL_MODAL_SCREEN):
        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "dismiss_error", "Close")]

        def __init__(self, *, title: str = "Error", message: str) -> None:
            super().__init__()
            self._error_title = title
            self._error_message = message

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="error-dialog"):
                yield _TEXTUAL_STATIC(self._error_title, id="error-dialog-title")
                with _TEXTUAL_VERTICAL(id="error-dialog-body"):
                    yield _TEXTUAL_STATIC(self._error_message, id="error-dialog-body-text")
                with _TEXTUAL_HORIZONTAL(id="error-dialog-actions"):
                    yield _TEXTUAL_BUTTON("Close", id="error-dialog-close", classes="raised-button")

        def on_button_pressed(self, event: Any) -> None:
            button_id = getattr(event.button, "id", "") or ""
            if button_id == "error-dialog-close":
                self.dismiss(None)

        def action_dismiss_error(self) -> None:
            self.dismiss(None)

    class _FilteredDirectoryTree(_TEXTUAL_DIRECTORY_TREE):
        def __init__(
            self,
            path: str,
            *,
            file_suffix: str | None = None,
            file_suffixes: Iterable[str] | None = None,
            directory_only: bool = False,
            show_stem: bool = False,
            **kwargs: Any,
        ) -> None:
            super().__init__(path, **kwargs)
            self._file_suffix = file_suffix.lower() if file_suffix else None
            self._file_suffixes = tuple(suffix.lower() for suffix in (file_suffixes or ())) if file_suffixes else None
            self._directory_only = directory_only
            self._show_stem = show_stem

        def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
            if self._directory_only:
                return (p for p in paths if p.is_dir())
            if self._file_suffixes:
                return (p for p in paths if not p.is_file() or p.suffix.lower() in self._file_suffixes)
            if self._file_suffix is None:
                return paths
            return (p for p in paths if not p.is_file() or p.suffix.lower() == self._file_suffix)

        def _populate_node(self: Any, node: Any, content: Iterable[Path]) -> None:
            node.remove_children()
            seen_stems: set[str] = set()
            for path in content:
                if self._show_stem and path.is_file():
                    stem = identifier_key(path.stem)
                    if stem in seen_stems:
                        continue
                    seen_stems.add(stem)
                label = path.stem if self._show_stem and path.is_file() else path.name
                node.add(label, data=_DirEntry(path), allow_expand=self._safe_is_dir(path))
            node.expand()

    class _FileBrowserScreenImpl(_TEXTUAL_MODAL_SCREEN):
        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "dismiss_cancel", "Cancel")]

        def __init__(
            self,
            *,
            start_paths: list[Path],
            candidates: tuple[tuple[str, tuple[str, ...]], ...] = (),
            file_suffix: str | None = None,
            file_suffixes: Iterable[str] | None = None,
            directory_only: bool = False,
            show_stem: bool = False,
        ) -> None:
            super().__init__()
            self._start_paths = start_paths if start_paths else [Path.home()]
            self._current_path: Path | None = None
            self._candidates = candidates
            self._candidate_name: str | None = None
            self._show_candidate_list = bool(candidates)
            self._file_suffix = file_suffix
            self._file_suffixes = tuple(file_suffixes) if file_suffixes else None
            self._directory_only = directory_only
            self._show_stem = show_stem

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="file-browser-dialog"):
                yield _TEXTUAL_STATIC(
                    "Select Folder" if self._directory_only else "Select Target File or Folder",
                    id="file-browser-title",
                )
                if len(self._start_paths) > 1 and not self._show_candidate_list:
                    with _TEXTUAL_HORIZONTAL(id="file-browser-dirs"):
                        for i, p in enumerate(self._start_paths):
                            yield _TEXTUAL_BUTTON(p.name or str(p), id=f"file-browser-dir-{i}", classes="raised-button")
                yield _TEXTUAL_STATIC("Highlighted: (none)", id="file-browser-selection")
                if self._show_candidate_list:
                    yield _TEXTUAL_STATIC(
                        "Discovered targets are grouped by base name so sibling files appear once.",
                        id="file-browser-intro",
                    )
                    yield _TEXTUAL_LIST_VIEW(id="file-browser-targets")
                else:
                    yield _FilteredDirectoryTree(
                        str(self._start_paths[0]),
                        id="file-browser-tree",
                        file_suffix=self._file_suffix,
                        file_suffixes=self._file_suffixes,
                        directory_only=self._directory_only,
                        show_stem=self._show_stem,
                    )
                with _TEXTUAL_HORIZONTAL(id="file-browser-actions"):
                    if self._directory_only:
                        yield _TEXTUAL_BUTTON("Go up", id="file-browser-up", classes="raised-button", disabled=True)
                    yield _TEXTUAL_BUTTON("Select", id="file-browser-select", classes="raised-button", disabled=True)
                    if self._candidates:
                        yield _TEXTUAL_BUTTON(
                            "Browse filesystem",
                            id="file-browser-browse-filesystem",
                            classes="raised-button",
                        )
                    yield _TEXTUAL_BUTTON("Cancel", id="file-browser-cancel", classes="raised-button")

        def on_mount(self) -> None:
            if self._show_candidate_list:
                list_view = _query_required(self, "#file-browser-targets", _TEXTUAL_LIST_VIEW)
                list_view.clear()
                for name, _paths in self._candidates:
                    list_view.append(_TEXTUAL_LIST_ITEM(_TEXTUAL_STATIC(name)))
                if self._candidates:
                    list_view.index = 0
                list_view.focus()
                self._set_candidate_selection(0)
                return
            _query_required(self, "#file-browser-tree").focus()
            if self._directory_only:
                self._refresh_up_button(self._start_paths[0])

        def _candidate_summary(self, index: int) -> str:
            if not (0 <= index < len(self._candidates)):
                return "Highlighted: (none)"
            name, paths = self._candidates[index]
            return f"Highlighted: {name} ({', '.join(paths)})"

        def _set_candidate_selection(self, index: int | None) -> None:
            if index is None or not (0 <= index < len(self._candidates)):
                self._candidate_name = None
                _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update("Highlighted: (none)")
                _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON).disabled = True
                return
            self._candidate_name = self._candidates[index][0]
            _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update(self._candidate_summary(index))
            _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON).disabled = False

        def _update_selection(self, path: Path) -> None:
            self._current_path = path
            _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update(f"Highlighted: {path}")
            select_button = _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON)
            if self._directory_only:
                select_button.label = "Select folder"
                select_button.disabled = not path.is_dir()
            elif (self._file_suffix is not None or self._file_suffixes is not None) and path.is_dir():
                select_button.label = "Open folder"
                select_button.disabled = False
            else:
                select_button.label = "Select"
                select_button.disabled = False

        def _refresh_up_button(self, path: Path) -> None:
            if not self._directory_only:
                return
            _query_required(self, "#file-browser-up", _TEXTUAL_BUTTON).disabled = path.parent == path

        def _navigate_up(self) -> None:
            if not self._directory_only:
                return
            tree = _query_required(self, "#file-browser-tree", _TEXTUAL_DIRECTORY_TREE)
            current = Path(tree.path)
            parent = current.parent
            if parent == current:
                return
            tree.path = parent
            self._current_path = parent
            _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update(f"Highlighted: {parent}")
            select_button = _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON)
            select_button.label = "Select folder"
            select_button.disabled = False
            self._refresh_up_button(parent)

        def on_list_view_highlighted(self, event: Any) -> None:
            if not self._show_candidate_list:
                return
            list_view = getattr(event, "list_view", None)
            if list_view is None or getattr(list_view, "id", None) != "file-browser-targets":
                return
            index = getattr(list_view, "index", None)
            self._set_candidate_selection(index if isinstance(index, int) else None)

        def on_list_view_selected(self, event: Any) -> None:
            if not self._show_candidate_list:
                return
            list_view = getattr(event, "list_view", None)
            if list_view is None or getattr(list_view, "id", None) != "file-browser-targets":
                return
            index = getattr(list_view, "index", None)
            if isinstance(index, int) and 0 <= index < len(self._candidates):
                self.dismiss(self._candidates[index][0])

        def on_tree_node_highlighted(self, event: Any) -> None:
            node_data = getattr(event.node, "data", None)
            if node_data is not None:
                path = getattr(node_data, "path", None)
                if isinstance(path, Path):
                    self._update_selection(path)

        def on_directory_tree_file_selected(self, event: Any) -> None:
            path = getattr(event, "path", None)
            if not isinstance(path, Path):
                return
            if self._directory_only and not path.is_dir():
                return
            self.dismiss(path)

        def on_button_pressed(self, event: Any) -> None:
            button_id = getattr(event.button, "id", "") or ""
            if button_id == "file-browser-cancel":
                self.dismiss(None)
            elif button_id == "file-browser-select":
                if self._show_candidate_list:
                    if self._candidate_name is not None:
                        self.dismiss(self._candidate_name)
                elif self._current_path is not None:
                    if self._file_suffix is not None and self._current_path.is_dir():
                        tree = _query_required(self, "#file-browser-tree", _TEXTUAL_DIRECTORY_TREE)
                        tree.path = self._current_path
                        self._current_path = None
                        _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update("Highlighted: (none)")
                        _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON).disabled = True
                        return
                    self.dismiss(self._current_path)
            elif button_id == "file-browser-up":
                self._navigate_up()
            elif button_id == "file-browser-browse-filesystem":
                self._show_candidate_list = False
                self.app.pop_screen()
                self.app.push_screen(_FileBrowserScreen(start_paths=self._start_paths))
            elif button_id.startswith("file-browser-dir-"):
                index = int(button_id[len("file-browser-dir-") :])
                new_path = self._start_paths[index]
                _query_required(self, "#file-browser-tree", _TEXTUAL_DIRECTORY_TREE).path = new_path
                self._current_path = None
                _query_required(self, "#file-browser-selection", _TEXTUAL_STATIC).update("Highlighted: (none)")
                _query_required(self, "#file-browser-select", _TEXTUAL_BUTTON).disabled = True

        def action_dismiss_cancel(self) -> None:
            self.dismiss(None)

    class _ProjectPickerScreenImpl(_TEXTUAL_MODAL_SCREEN):
        """Modal to pick a ``.slproj`` configuration and Open/Delete it.

        Lists only ``.slproj`` files (never folders). Highlighting a file never
        opens it; the user must press Open (or Enter) to load it, or Delete to
        remove it after confirmation.
        """

        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "dismiss_cancel", "Cancel")]

        def __init__(self, *, projects_dir: Path) -> None:
            super().__init__()
            self._projects_dir = projects_dir
            self._project_paths: list[Path] = []
            self._selected_path: Path | None = None

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="project-picker-dialog"):
                yield _TEXTUAL_STATIC("Open Configuration", id="project-picker-title")
                yield _TEXTUAL_STATIC(
                    "Select a configuration, type its path, or choose Browse.",
                    id="project-picker-intro",
                )
                yield _TEXTUAL_INPUT(
                    placeholder="Path to a .slproj file",
                    id="project-picker-path",
                )
                yield _TEXTUAL_LIST_VIEW(id="project-picker-list")
                with _TEXTUAL_HORIZONTAL(id="project-picker-actions"):
                    yield _TEXTUAL_BUTTON("Open", id="project-picker-open", classes="raised-button", disabled=True)
                    yield _TEXTUAL_BUTTON("Browse", id="project-picker-browse", classes="raised-button")
                    yield _TEXTUAL_BUTTON("Delete", id="project-picker-delete", classes="raised-button", disabled=True)
                    yield _TEXTUAL_BUTTON("Cancel", id="project-picker-cancel", classes="raised-button")

        def on_mount(self) -> None:
            self._refresh_list()

        def _refresh_list(self) -> None:
            self._project_paths = sorted(
                (p for p in self._projects_dir.glob("*.slproj") if p.is_file()),
                key=_configuration_file_sort_key,
            )
            list_view = _query_required(self, "#project-picker-list", _TEXTUAL_LIST_VIEW)
            list_view.clear()
            for index, path in enumerate(self._project_paths):
                item = _TEXTUAL_LIST_ITEM(_TEXTUAL_STATIC(path.stem))
                if index == 0:
                    # Marking the item keeps it visible while ``clear`` queues
                    # its highlight reset; the index is restored after mount.
                    item.set_class(True, "-highlight")
                list_view.append(item)
            self._set_selection(None)
            if self._project_paths:
                self._select_first_project()
                list_view.call_after_refresh(self._select_first_project)
                list_view.focus()

        def _select_first_project(self) -> None:
            """Select the first project once the rebuilt list has mounted."""
            if not self._project_paths:
                return
            list_view = _query_required(self, "#project-picker-list", _TEXTUAL_LIST_VIEW)
            if len(getattr(list_view, "children", ())):
                list_view.index = 0
            self._set_selection(self._project_paths[0])

        def _set_selection(self, path: Path | None) -> None:
            self._selected_path = path
            self._refresh_open_state()
            _query_required(self, "#project-picker-delete", _TEXTUAL_BUTTON).disabled = path is None

        def _typed_path(self) -> Path | None:
            raw = str(_query_required(self, "#project-picker-path", _TEXTUAL_INPUT).value or "").strip()
            if not raw:
                return None
            path = Path(raw).expanduser()
            return path if path.is_absolute() else (Path.cwd() / path).resolve()

        def _open_target(self) -> Path | None:
            return self._typed_path() or self._selected_path

        def _refresh_open_state(self) -> None:
            _query_required(self, "#project-picker-open", _TEXTUAL_BUTTON).disabled = self._open_target() is None

        def _browse_for_project(self) -> None:
            start = self._projects_dir if self._projects_dir.is_dir() else Path.cwd()
            self.app.push_screen(
                _FileBrowserScreen(start_paths=[start], file_suffix=_SLPROJ_FILENAME),
                self._on_browse_result,
            )

        def _on_browse_result(self, result: object | None) -> None:
            if isinstance(result, Path):
                self.dismiss(result)

        def on_input_changed(self, event: Any) -> None:
            if getattr(getattr(event, "input", None), "id", None) == "project-picker-path":
                self._refresh_open_state()

        def on_list_view_highlighted(self, event: Any) -> None:
            list_view = getattr(event, "list_view", None)
            if list_view is None or getattr(list_view, "id", None) != "project-picker-list":
                return
            index = getattr(list_view, "index", None)
            if isinstance(index, int) and 0 <= index < len(self._project_paths):
                self._set_selection(self._project_paths[index])
            elif len(getattr(list_view, "children", ())) and self._project_paths:
                # ``clear`` posts a highlight reset during a rebuild. Restore
                # the first row instead of leaving Open and Delete disabled.
                list_view.index = 0
                self._set_selection(self._project_paths[0])
            else:
                self._set_selection(None)

        def on_button_pressed(self, event: Any) -> None:
            button_id = getattr(event.button, "id", "") or ""
            if button_id == "project-picker-open":
                target = self._open_target()
                if target is not None:
                    self.dismiss(target)
            elif button_id == "project-picker-browse":
                self._browse_for_project()
            elif button_id == "project-picker-delete":
                if self._selected_path is not None:
                    self.dismiss(("delete", self._selected_path))
            elif button_id == "project-picker-cancel":
                self.dismiss(None)

        def action_dismiss_cancel(self) -> None:
            self.dismiss(None)

    class _AstRefreshModalScreenImpl(_TEXTUAL_MODAL_SCREEN):
        """Blocking modal that checks/rebuilds the opened project's cached ASTs.

        Pushed on top of the main shell right after a project is opened, so the
        user cannot interact with Analyze/Setup/Results until the cache check
        completes. Dismisses with an ``_AstRefreshModalResult``.

        A failed load reports every dependency it tried plus every warning it
        collected, which is far taller than a terminal. The report therefore
        lives in a scrolling region inside a size-bounded dialog, and the Close
        button (and Escape) always leaves the modal even if a rebuild hangs, so
        an oversized report can never leave the shell unreachable.
        """

        BINDINGS: ClassVar[list[tuple[str, str, str]]] = [("escape", "close", "Close")]

        #: Tail of the status log rendered inside the dialog. The complete log
        #: still travels in the result, so the Output pane keeps every line.
        _RENDERED_STATUS_TAIL = 200

        def __init__(self, *, refresh_fn: Any) -> None:
            super().__init__()
            self._refresh_fn = refresh_fn
            self._status_lines: list[str] = ["Starting cached AST refresh..."]
            self._activity_line: str | None = None
            self._refresh_failed = False
            self._refresh_exception: BaseException | None = None
            self._dismissed = False

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_VERTICAL(id="ast-refresh-dialog"):
                yield _TEXTUAL_STATIC("Refreshing cached ASTs", id="ast-refresh-title")
                yield _TEXTUAL_STATIC(
                    "Checking the cached project graphs for the opened configuration before you can select analyses.",
                    id="ast-refresh-body",
                )
                with _TEXTUAL_VERTICAL_SCROLL(id="ast-refresh-log"):
                    yield _TEXTUAL_STATIC("\n".join(self._status_lines), id="ast-refresh-status")
                    yield _TEXTUAL_STATIC("", id="ast-refresh-activity")
                with _TEXTUAL_HORIZONTAL(id="ast-refresh-actions"):
                    yield _TEXTUAL_BUTTON("Close", id="ast-refresh-close", classes="raised-button dialog-button")

        def on_mount(self) -> None:
            self.query_one("#ast-refresh-close", _TEXTUAL_BUTTON).focus()
            threading.Thread(target=self._run_refresh, daemon=True).start()

        def on_button_pressed(self, event: Any) -> None:
            if getattr(event.button, "id", "") == "ast-refresh-close":
                self.action_close()

        def action_close(self) -> None:
            """Leave the modal without claiming a result for a rebuild still running.

            The refresh thread may finish later; its outcome is logged rather
            than dismissed twice.
            """
            if self._dismissed:
                return
            self._dismissed = True
            self.dismiss(None)

        def _render_status_text(self) -> str:
            lines = self._status_lines
            if len(lines) <= self._RENDERED_STATUS_TAIL:
                return "\n".join(lines)
            hidden = len(lines) - self._RENDERED_STATUS_TAIL
            return "\n".join(
                [
                    f"... {hidden} earlier line(s) hidden; the full report is written to Output.",
                    *lines[-self._RENDERED_STATUS_TAIL :],
                ]
            )

        def _update_status(self, message: str) -> None:
            if self._dismissed:
                return
            normalized = message.replace("\r\n", "\n").replace("\r", "\n")
            if not normalized:
                return
            parts = normalized.split("\n")
            for part in parts:
                if part.startswith("Loading "):
                    self._activity_line = part
                    self.query_one("#ast-refresh-activity", _TEXTUAL_STATIC).update(part)
                elif part == "":
                    self._status_lines.append("")
                else:
                    self._status_lines.append(part)
                    self._activity_line = None
                    self.query_one("#ast-refresh-activity", _TEXTUAL_STATIC).update("")
            self.query_one("#ast-refresh-status", _TEXTUAL_STATIC).update(self._render_status_text())

        def _call_on_ui(self, callback: Any, *args: object, **kwargs: object) -> None:
            try:
                self.app.call_from_thread(callback, *args, **kwargs)
            except (AttributeError, RuntimeError, _NoActiveAppError):
                # There is no running app to marshal onto, so the callback stays
                # on the worker thread. Running it here would touch widgets off
                # the UI thread, which is what this hop exists to prevent.
                _LOGGER.debug("Skipping UI callback %r: no running app to dispatch to", callback)

        def _emit_status(self, *parts: object) -> None:
            rendered_parts = [str(part) for part in parts if part is not None]
            if not rendered_parts:
                return
            message = (
                " ".join(part.strip() for part in rendered_parts) if len(rendered_parts) > 1 else rendered_parts[0]
            )
            if not message.strip():
                return
            self._call_on_ui(self._update_status, message)

        def _finish_refresh(self, *, ok: bool, exc: BaseException | None) -> None:
            self._refresh_failed = not ok
            self._refresh_exception = exc
            if self._dismissed:
                # The user closed the modal while the rebuild was still running.
                # The report stays available from the next refresh, and the
                # result must not dismiss a screen that is already gone.
                _LOGGER.info("AST cache refresh finished after the modal was closed (ok=%s)", ok)
                return
            result = _AstRefreshModalResult(ok=ok, output="\n".join(self._status_lines).strip("\n"))
            self._dismissed = True
            self.dismiss(result)

        def _run_refresh(self) -> None:
            refresh_ok = False
            refresh_exception: BaseException | None = None
            try:
                refresh_ok = bool(self._refresh_fn(self._emit_status))
            except Exception as exc:  # noqa: BLE001 - never let a worker traceback reach the TUI
                refresh_ok = False
                refresh_exception = exc
                self._call_on_ui(self._update_status, f"AST cache refresh failed: {exc}")
            finally:
                self._call_on_ui(self._finish_refresh, ok=refresh_ok, exc=refresh_exception)

    class _MenubarWidgetImpl(_TEXTUAL_VERTICAL):
        """A flat horizontal bar of action buttons (no dropdowns)."""

        def __init__(
            self,
            menus: list[tuple[str, str]] | None = None,
        ) -> None:
            super().__init__(id="menubar")
            self._menu_items = menus or []

        def compose(self) -> _TEXTUAL_COMPOSE_RESULT:
            with _TEXTUAL_HORIZONTAL(id="menubar-actions"):
                for label, action_id in self._menu_items:
                    yield _TEXTUAL_BUTTON(label, id=action_id, classes="menubar-button")

    _InteractionPane = _InteractionPaneImpl
    _HelpScreen = _HelpScreenImpl
    _ErrorScreen = _ErrorScreenImpl
    _FileBrowserScreen = _FileBrowserScreenImpl
    _ProjectPickerScreen = _ProjectPickerScreenImpl
    _AstRefreshModalScreen = _AstRefreshModalScreenImpl
    _MenubarWidget = _MenubarWidgetImpl
else:  # pragma: no cover - optional dependency path
    _InteractionPane: Any = None
    _HelpScreen: Any = None
    _ErrorScreen: Any = None
    _FileBrowserScreen: Any = None
    _ProjectPickerScreen: Any = None
    _AstRefreshModalScreen: Any = None
    _MenubarWidget: Any = None
