from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, TypeIs, overload

from textual.app import App as _App
from textual.app import ComposeResult as _ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal as _HorizontalBase
from textual.containers import Vertical as _VerticalBase
from textual.containers import VerticalScroll as _VerticalScrollBase
from textual.events import Key as _KeyEvent
from textual.screen import ModalScreen as _ModalScreenBase
from textual.widget import Widget as _Widget
from textual.widgets import Button as _ButtonBase
from textual.widgets import DirectoryTree as _DirectoryTreeBase
from textual.widgets import Input as _InputBase
from textual.widgets import ListItem as _ListItemBase
from textual.widgets import ListView as _ListViewBase
from textual.widgets import Tree as _TreeBase

from ..project.io import SLPROJ_SUFFIX
from ..utils.casefolding import casefold_key, identifier_key
from ._app_textual_shared import (
    InteractionRequest,
    _CompatStatic,
    _InteractionResponse,
    _menu_option_keys,
    _query_required,
    _QueryHost,
    advance_menu_choice_buffer,
    interaction_ledger_text,
)

_TEXTUAL_SUPPORTED_RANGE = "textual>=8.2.7,<9"
try:
    from textual._context import NoActiveAppError as _NoActiveAppError
    from textual.widgets._directory_tree import DirEntry as _DirEntry
    from textual.widgets._tree import TreeNode as _TreeNode
except ImportError as exc:  # pragma: no cover - only reached on an unsupported Textual install
    raise ImportError(
        f"SattLint's terminal UI supports {_TEXTUAL_SUPPORTED_RANGE}. The installed Textual package does not "
        "expose textual._context.NoActiveAppError, textual.widgets._directory_tree.DirEntry, or "
        "textual.widgets._tree.TreeNode, which the shell builds on. Install a supported version with: "
        f"pip install '{_TEXTUAL_SUPPORTED_RANGE}'"
    ) from exc

_LOGGER = logging.getLogger(__name__)


def _is_query_host(widget_owner: object) -> TypeIs[_QueryHost]:
    return hasattr(widget_owner, "query_exactly_one")


@overload
def _require_widget(widget_owner: object, selector: str) -> _Widget: ...


@overload
def _require_widget[WidgetT: _Widget](widget_owner: object, selector: str, expected_type: type[WidgetT]) -> WidgetT: ...


def _require_widget[WidgetT: _Widget](
    widget_owner: object, selector: str, expected_type: type[WidgetT] | None = None
) -> _Widget:
    """Look up a child widget from a host that owns a query surface."""
    if not _is_query_host(widget_owner):
        raise TypeError("widget owner cannot query children")
    if expected_type is None:
        return _query_required(widget_owner, selector)
    return _query_required(widget_owner, selector, expected_type)


#: The one configuration-file suffix, folded once for the case-insensitive
#: match that project discovery applies.
_SLPROJ_SUFFIX_KEY = SLPROJ_SUFFIX.upper()


def _configuration_file_sort_key(path: Path) -> str:
    """Order configuration picker rows by their displayed file label.

    A configuration file name is an ordinary file-system label, not a SattLine
    name, so it folds as text rather than by the language identity rule.
    """
    label = path.name
    return casefold_key(label)


#: A bounded one-entry-per-directory memo of the saved configuration listing.
#: The directory's status metadata is the validation proof: a created or
#: removed configuration moves it, while a routine shell state refresh reuses
#: the already-built listing instead of scanning the directory again.
_SAVED_CONFIGURATION_LIMIT = 8
_SAVED_CONFIGURATION_CACHE: dict[str, tuple[tuple[int, int, int, int], tuple[Path, ...]]] = {}


def _saved_configuration_directory_key(projects_dir: Path) -> tuple[int, int, int, int] | None:
    try:
        status = projects_dir.stat()
    except OSError:
        return None
    return (status.st_mtime_ns, status.st_ctime_ns, status.st_size, status.st_ino)


def _saved_configuration_paths(projects_dir: Path) -> tuple[Path, ...]:
    """Return the saved configuration files in display order."""
    cache_key = str(projects_dir)
    directory_key = _saved_configuration_directory_key(projects_dir)
    if directory_key is not None:
        cached = _SAVED_CONFIGURATION_CACHE.get(cache_key)
        if cached is not None and cached[0] == directory_key:
            return cached[1]
    try:
        entries = tuple(projects_dir.iterdir())
    except OSError:
        return ()
    paths = tuple(
        sorted(
            (path for path in entries if path.is_file() and path.suffix.upper() == _SLPROJ_SUFFIX_KEY),
            key=_configuration_file_sort_key,
        )
    )
    if directory_key is not None:
        if len(_SAVED_CONFIGURATION_CACHE) >= _SAVED_CONFIGURATION_LIMIT:
            del _SAVED_CONFIGURATION_CACHE[next(iter(_SAVED_CONFIGURATION_CACHE))]
        _SAVED_CONFIGURATION_CACHE[cache_key] = (directory_key, paths)
    return paths


@dataclass(frozen=True)
class _AstRefreshModalResult:
    ok: bool
    output: str


class _InteractionPaneImpl(_VerticalBase):
    if TYPE_CHECKING:
        app: _App[object]

    BINDINGS: ClassVar[list[BindingType]] = [
        ("enter", "submit_or_activate", "Select"),
        ("escape", "cancel_or_back", "Back"),
        ("backspace", "erase_choice", "Erase"),
        ("tab", "focus_next_control", "Next"),
        ("shift+tab", "focus_previous_control", "Prev"),
    ]

    def __init__(
        self, request: InteractionRequest, *, submit_response_fn: Callable[[_InteractionResponse], None]
    ) -> None:
        super().__init__()
        self._request = request
        self._submit_response_fn = submit_response_fn
        self._choice_buffer = ""

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="interaction-screen"), _VerticalBase(id="interaction-dialog"):
            if self._request.title:
                yield _CompatStatic(self._request.title, id="interaction-title")
            if self._request.intro:
                yield _CompatStatic(self._request.intro, id="interaction-intro")
            if self._request.note:
                yield _CompatStatic(self._request.note, id="interaction-note")
            if self._request.message:
                yield _CompatStatic(self._request.message, id="interaction-message")
            yield _CompatStatic("", id="interaction-ledger")

            if self._request.kind == "menu":
                if self._request.options:
                    with _VerticalBase(id="interaction-options"):
                        for option in self._request.options:
                            label = f"{option.key}) {option.label}".strip()
                            if option.description:
                                label = f"{label} - {option.description}"
                            yield _ButtonBase(
                                label,
                                id=f"option-{option.key}",
                                classes="raised-button menu-button",
                            )
                else:
                    # A menu with nothing to choose still needs a control to
                    # leave, or the pane cannot mount.
                    yield _CompatStatic("No options are available.", id="interaction-empty")
                    yield _ButtonBase("Continue", id="continue", classes="raised-button dialog-button")
            elif self._request.kind == "prompt":
                yield _InputBase(value=self._request.default or "", id="interaction-input")
                with _HorizontalBase(id="interaction-actions"):
                    yield _ButtonBase("Submit", id="submit", classes="raised-button dialog-button")
                    yield _ButtonBase("Cancel", id="cancel", classes="raised-button dialog-button")
            elif self._request.kind == "confirm":
                with _HorizontalBase(id="interaction-actions"):
                    yield _ButtonBase("Yes", id="yes", classes="raised-button dialog-button")
                    yield _ButtonBase("No", id="no", classes="raised-button dialog-button")
            else:
                yield _ButtonBase("Continue", id="continue", classes="raised-button dialog-button")

    def on_mount(self) -> None:
        self._refresh_ledger()
        if self._request.kind == "prompt":
            self.query_one("#interaction-input", _InputBase).focus()
            return
        if self._request.kind == "menu" and self._request.options:
            first_key = self._request.options[0].key
            self.query_one(f"#option-{first_key}", _ButtonBase).focus()
            return
        default_button_id = "yes" if self._request.kind == "confirm" else "continue"
        self.query_one(f"#{default_button_id}", _ButtonBase).focus()

    def _refresh_ledger(self) -> None:
        self.query_one("#interaction-ledger", _CompatStatic).update(
            interaction_ledger_text(self._request, self._choice_buffer)
        )

    def _focus_matching_option(self, choice_prefix: str) -> None:
        if self._request.kind != "menu" or not choice_prefix:
            return
        for option_key in _menu_option_keys(self._request.options):
            if option_key.startswith(choice_prefix):
                self.query_one(f"#option-{option_key}", _ButtonBase).focus()
                return

    def _focused_menu_choice(self) -> str | None:
        focused = self.app.focused
        focused_id = focused.id if focused is not None else None
        if isinstance(focused_id, str) and focused_id.startswith("option-"):
            return focused_id.removeprefix("option-")
        return None

    def _submit_response(self, response: _InteractionResponse, *, cancelled: bool = False) -> None:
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
            self._submit_response(self.query_one("#interaction-input", _InputBase).value)
            return
        if self._request.kind == "confirm":
            focused = self.app.focused
            focused_id = focused.id if focused is not None else None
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
        self.screen.focus_next()

    def action_focus_previous_control(self) -> None:
        self.screen.focus_previous()

    def on_key(self, event: _KeyEvent) -> None:
        if self._request.kind == "menu":
            key = event.key
            if len(key) == 1 and key.isprintable():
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
            key = event.key
            if key in {"y", "Y"}:
                self._submit_response(True)
                event.stop()
            elif key in {"n", "N"}:
                self._submit_response(False)
                event.stop()

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if self._request.kind == "menu" and button_id.startswith("option-"):
            self._submit_response(button_id.removeprefix("option-"))
            return
        if self._request.kind == "prompt":
            if button_id == "submit":
                self._submit_response(self.query_one("#interaction-input", _InputBase).value)
                return
            if button_id == "cancel":
                self._submit_response(self._request.default)
                return
        if self._request.kind == "confirm":
            self._submit_response(button_id == "yes")
            return
        self._submit_response(None)

    def on_input_submitted(self, event: _InputBase.Submitted) -> None:
        if self._request.kind == "prompt":
            self._submit_response(event.value)


class _HelpScreenImpl(_ModalScreenBase[None]):
    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss_help", "Close")]

    def __init__(self, *, help_text: str) -> None:
        super().__init__()
        self._help_text = help_text

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="help-dialog"):
            yield _CompatStatic("Help & Guide", id="help-dialog-title")
            with _VerticalBase(id="help-dialog-body"):
                yield _CompatStatic(self._help_text, id="help-dialog-body-text")
            with _HorizontalBase(id="help-dialog-actions"):
                yield _ButtonBase("Close guide", id="help-dialog-close", classes="raised-button")

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "help-dialog-close":
            self.dismiss(None)

    def action_dismiss_help(self) -> None:
        self.dismiss(None)


class _ErrorScreenImpl(_ModalScreenBase[None]):
    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss_error", "Close")]

    def __init__(self, *, title: str = "Error", message: str) -> None:
        super().__init__()
        self._error_title = title
        self._error_message = message

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="error-dialog"):
            yield _CompatStatic(self._error_title, id="error-dialog-title")
            with _VerticalBase(id="error-dialog-body"):
                yield _CompatStatic(self._error_message, id="error-dialog-body-text")
            with _HorizontalBase(id="error-dialog-actions"):
                yield _ButtonBase("Close", id="error-dialog-close", classes="raised-button")

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "error-dialog-close":
            self.dismiss(None)

    def action_dismiss_error(self) -> None:
        self.dismiss(None)


class _NumberPromptScreenImpl(_ModalScreenBase[str | None]):
    """A small centered popup for one whole-number setting.

    Number settings are short values, so a modal dialog keeps the view behind
    it visible instead of replacing the workspace with an inline prompt pane.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "Cancel")]

    def __init__(self, *, title: str, message: str, default: str) -> None:
        super().__init__()
        self._prompt_title = title
        self._prompt_message = message
        self._default = default

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="number-prompt-dialog"):
            yield _CompatStatic(self._prompt_title, id="number-prompt-title")
            yield _CompatStatic(self._prompt_message, id="number-prompt-message")
            yield _InputBase(value=self._default, type="integer", id="number-prompt-input")
            with _HorizontalBase(id="number-prompt-actions"):
                yield _ButtonBase("Submit", id="number-prompt-submit", classes="raised-button dialog-button")
                yield _ButtonBase("Cancel", id="number-prompt-cancel", classes="raised-button dialog-button")

    def on_mount(self) -> None:
        self.query_one("#number-prompt-input", _InputBase).focus()

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "number-prompt-submit":
            self._submit()
        elif button_id == "number-prompt-cancel":
            self.dismiss(None)

    def on_input_submitted(self, _event: _InputBase.Submitted) -> None:
        self._submit()

    def _submit(self) -> None:
        self.dismiss(self.query_one("#number-prompt-input", _InputBase).value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class _ConfirmScreenImpl(_ModalScreenBase[bool]):
    """A small yes/no confirmation popup over the current view.

    The Results view stays mounted behind it, unlike the interaction pane that
    replaced the whole workspace. Escape and No both answer no; the dialog
    keeps its own focus trap while it is open.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancel", "Cancel")]

    def __init__(
        self,
        *,
        title: str,
        message: str,
        note: str = "",
        confirm_label: str = "Yes",
        cancel_label: str = "No",
    ) -> None:
        super().__init__()
        self._confirm_title = title
        self._confirm_message = message
        self._confirm_note = note
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="confirm-dialog"):
            yield _CompatStatic(self._confirm_title, id="confirm-title")
            yield _CompatStatic(self._confirm_message, id="confirm-message")
            if self._confirm_note:
                yield _CompatStatic(self._confirm_note, id="confirm-note")
            with _HorizontalBase(id="confirm-actions"):
                yield _ButtonBase(self._confirm_label, id="confirm-yes", classes="raised-button dialog-button")
                yield _ButtonBase(self._cancel_label, id="confirm-no", classes="raised-button dialog-button")

    def on_mount(self) -> None:
        self.query_one("#confirm-yes", _ButtonBase).focus()

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "confirm-yes":
            self.dismiss(True)
        elif button_id == "confirm-no":
            self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)


class _FilteredDirectoryTree(_DirectoryTreeBase):
    def __init__(
        self,
        path: str,
        *,
        file_suffix: str | None = None,
        file_suffixes: Iterable[str] | None = None,
        directory_only: bool = False,
        show_stem: bool = False,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__(path, name=name, id=id, classes=classes, disabled=disabled)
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

    def _populate_node(self, node: _TreeNode[_DirEntry], content: Iterable[Path]) -> None:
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


class _FileBrowserScreenImpl(_ModalScreenBase[Path | str | None]):
    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss_cancel", "Cancel")]

    if TYPE_CHECKING:
        app: _App[object]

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

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="file-browser-dialog"):
            yield _CompatStatic(
                "Select Folder" if self._directory_only else "Select Target File or Folder",
                id="file-browser-title",
            )
            if len(self._start_paths) > 1 and not self._show_candidate_list:
                with _HorizontalBase(id="file-browser-dirs"):
                    for i, p in enumerate(self._start_paths):
                        yield _ButtonBase(p.name or str(p), id=f"file-browser-dir-{i}", classes="raised-button")
            yield _CompatStatic("Highlighted: (none)", id="file-browser-selection")
            if self._show_candidate_list:
                yield _CompatStatic(
                    "Discovered targets are grouped by base name so sibling files appear once.",
                    id="file-browser-intro",
                )
                yield _ListViewBase(id="file-browser-targets")
            else:
                yield _FilteredDirectoryTree(
                    str(self._start_paths[0]),
                    id="file-browser-tree",
                    file_suffix=self._file_suffix,
                    file_suffixes=self._file_suffixes,
                    directory_only=self._directory_only,
                    show_stem=self._show_stem,
                )
            with _HorizontalBase(id="file-browser-actions"):
                if self._directory_only:
                    yield _ButtonBase("Go up", id="file-browser-up", classes="raised-button", disabled=True)
                yield _ButtonBase("Select", id="file-browser-select", classes="raised-button", disabled=True)
                if self._candidates:
                    yield _ButtonBase(
                        "Browse filesystem",
                        id="file-browser-browse-filesystem",
                        classes="raised-button",
                    )
                yield _ButtonBase("Cancel", id="file-browser-cancel", classes="raised-button")

    def on_mount(self) -> None:
        if self._show_candidate_list:
            list_view = _require_widget(self, "#file-browser-targets", _ListViewBase)
            list_view.clear()
            for name, _paths in self._candidates:
                list_view.append(_ListItemBase(_CompatStatic(name)))
            if self._candidates:
                list_view.index = 0
            list_view.focus()
            self._set_candidate_selection(0)
            return
        _require_widget(self, "#file-browser-tree").focus()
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
            _require_widget(self, "#file-browser-selection", _CompatStatic).update("Highlighted: (none)")
            _require_widget(self, "#file-browser-select", _ButtonBase).disabled = True
            return
        self._candidate_name = self._candidates[index][0]
        _require_widget(self, "#file-browser-selection", _CompatStatic).update(self._candidate_summary(index))
        _require_widget(self, "#file-browser-select", _ButtonBase).disabled = False

    def _update_selection(self, path: Path) -> None:
        self._current_path = path
        _require_widget(self, "#file-browser-selection", _CompatStatic).update(f"Highlighted: {path}")
        select_button = _require_widget(self, "#file-browser-select", _ButtonBase)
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
        _require_widget(self, "#file-browser-up", _ButtonBase).disabled = path.parent == path

    def _navigate_up(self) -> None:
        if not self._directory_only:
            return
        tree = _require_widget(self, "#file-browser-tree", _DirectoryTreeBase)
        current = Path(tree.path)
        parent = current.parent
        if parent == current:
            return
        tree.path = parent
        self._current_path = parent
        _require_widget(self, "#file-browser-selection", _CompatStatic).update(f"Highlighted: {parent}")
        select_button = _require_widget(self, "#file-browser-select", _ButtonBase)
        select_button.label = "Select folder"
        select_button.disabled = False
        self._refresh_up_button(parent)

    def on_list_view_highlighted(self, event: _ListViewBase.Highlighted) -> None:
        if not self._show_candidate_list:
            return
        list_view = event.list_view
        if list_view.id != "file-browser-targets":
            return
        index = list_view.index
        self._set_candidate_selection(index if isinstance(index, int) else None)

    def on_list_view_selected(self, event: _ListViewBase.Selected) -> None:
        if not self._show_candidate_list:
            return
        list_view = event.list_view
        if list_view.id != "file-browser-targets":
            return
        index = list_view.index
        if isinstance(index, int) and 0 <= index < len(self._candidates):
            self.dismiss(self._candidates[index][0])

    def on_tree_node_highlighted(self, event: _TreeBase.NodeHighlighted[_DirEntry]) -> None:
        node_data = event.node.data
        if node_data is not None:
            self._update_selection(node_data.path)

    def on_directory_tree_file_selected(self, event: _DirectoryTreeBase.FileSelected) -> None:
        path = event.path
        if self._directory_only and not path.is_dir():
            return
        self.dismiss(path)

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "file-browser-cancel":
            self.dismiss(None)
        elif button_id == "file-browser-select":
            if self._show_candidate_list:
                if self._candidate_name is not None:
                    self.dismiss(self._candidate_name)
            elif self._current_path is not None:
                if self._file_suffix is not None and self._current_path.is_dir():
                    tree = _require_widget(self, "#file-browser-tree", _DirectoryTreeBase)
                    tree.path = self._current_path
                    self._current_path = None
                    _require_widget(self, "#file-browser-selection", _CompatStatic).update("Highlighted: (none)")
                    _require_widget(self, "#file-browser-select", _ButtonBase).disabled = True
                    return
                self.dismiss(self._current_path)
        elif button_id == "file-browser-up":
            self._navigate_up()
        elif button_id == "file-browser-browse-filesystem":
            self._show_candidate_list = False
            self.app.pop_screen()
            self.app.push_screen(_FileBrowserScreenImpl(start_paths=self._start_paths))
        elif button_id.startswith("file-browser-dir-"):
            index = int(button_id[len("file-browser-dir-") :])
            new_path = self._start_paths[index]
            _require_widget(self, "#file-browser-tree", _DirectoryTreeBase).path = new_path
            self._current_path = None
            _require_widget(self, "#file-browser-selection", _CompatStatic).update("Highlighted: (none)")
            _require_widget(self, "#file-browser-select", _ButtonBase).disabled = True

    def action_dismiss_cancel(self) -> None:
        self.dismiss(None)


class _ProjectPickerScreenImpl(_ModalScreenBase[Path | tuple[str, Path] | None]):
    """Modal to pick a ``.slproj`` configuration and Open/Delete it.

    Lists only ``.slproj`` files (never folders). Highlighting a file never
    opens it; the user must press Open (or Enter) to load it, or Delete to
    remove it after confirmation.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss_cancel", "Cancel")]

    if TYPE_CHECKING:
        app: _App[object]

    def __init__(self, *, projects_dir: Path) -> None:
        super().__init__()
        self._projects_dir = projects_dir
        self._project_paths: list[Path] = []
        self._selected_path: Path | None = None

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="project-picker-dialog"):
            yield _CompatStatic("Open Configuration", id="project-picker-title")
            yield _CompatStatic(
                "Select a configuration.",
                id="project-picker-intro",
            )
            yield _ListViewBase(id="project-picker-list")
            with _HorizontalBase(id="project-picker-actions"):
                yield _ButtonBase("Open", id="project-picker-open", classes="raised-button", disabled=True)
                yield _ButtonBase("Delete", id="project-picker-delete", classes="raised-button", disabled=True)
                yield _ButtonBase("Cancel", id="project-picker-cancel", classes="raised-button")

    def on_mount(self) -> None:
        self._refresh_list()

    def _refresh_list(self) -> None:
        self._project_paths = list(_saved_configuration_paths(self._projects_dir))
        list_view = _require_widget(self, "#project-picker-list", _ListViewBase)
        list_view.clear()
        for index, path in enumerate(self._project_paths):
            item = _ListItemBase(_CompatStatic(path.stem))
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
        list_view = _require_widget(self, "#project-picker-list", _ListViewBase)
        if len(list_view.children):
            list_view.index = 0
        self._set_selection(self._project_paths[0])

    def _set_selection(self, path: Path | None) -> None:
        self._selected_path = path
        self._refresh_open_state()
        _require_widget(self, "#project-picker-delete", _ButtonBase).disabled = path is None

    def _open_target(self) -> Path | None:
        return self._selected_path

    def _refresh_open_state(self) -> None:
        _require_widget(self, "#project-picker-open", _ButtonBase).disabled = self._open_target() is None

    def on_list_view_highlighted(self, event: _ListViewBase.Highlighted) -> None:
        list_view = event.list_view
        if list_view.id != "project-picker-list":
            return
        index = list_view.index
        if isinstance(index, int) and 0 <= index < len(self._project_paths):
            self._set_selection(self._project_paths[index])
        elif len(list_view.children) and self._project_paths:
            # ``clear`` posts a highlight reset during a rebuild. Restore
            # the first row instead of leaving Open and Delete disabled.
            list_view.index = 0
            self._set_selection(self._project_paths[0])
        else:
            self._set_selection(None)

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        button_id = event.button.id or ""
        if button_id == "project-picker-open":
            target = self._open_target()
            if target is not None:
                self.dismiss(target)
        elif button_id == "project-picker-delete":
            if self._selected_path is not None:
                self.dismiss(("delete", self._selected_path))
        elif button_id == "project-picker-cancel":
            self.dismiss(None)

    def action_dismiss_cancel(self) -> None:
        self.dismiss(None)


class _AstRefreshModalScreenImpl(_ModalScreenBase[_AstRefreshModalResult | None]):
    """Blocking modal that refreshes the opened project's parser AST cache.

    Pushed on top of the main shell right after a project is opened, so the
    user cannot interact with Analyze/Setup/Results until the parser load
    completes. Dismisses with an ``_AstRefreshModalResult``.

    A failed load reports every dependency it tried plus every warning it
    collected, which is far taller than a terminal. The report therefore
    lives in a scrolling region inside a size-bounded dialog, and the Close
    button (and Escape) always leaves the modal even if a rebuild hangs, so
    an oversized report can never leave the shell unreachable.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "close", "Close")]

    if TYPE_CHECKING:
        app: _App[object]

    #: Tail of the status log rendered inside the dialog. The complete log
    #: still travels in the result, so the Output pane keeps every line.
    _RENDERED_STATUS_TAIL = 200

    def __init__(self, *, refresh_fn: Callable[[Callable[..., None]], bool]) -> None:
        super().__init__()
        self._refresh_fn = refresh_fn
        self._status_lines: list[str] = ["Starting parser AST cache refresh..."]
        self._activity_line: str | None = None
        self._refresh_failed = False
        self._refresh_exception: BaseException | None = None
        self._dismissed = False

    def compose(self) -> _ComposeResult:
        with _VerticalBase(id="ast-refresh-dialog"):
            yield _CompatStatic("Refreshing parser AST cache", id="ast-refresh-title")
            yield _CompatStatic(
                "Loading each target so the parser can validate its per-file AST cache before you select analyses.",
                id="ast-refresh-body",
            )
            with _VerticalScrollBase(id="ast-refresh-log"):
                yield _CompatStatic("\n".join(self._status_lines), id="ast-refresh-status")
                yield _CompatStatic("", id="ast-refresh-activity")
            with _HorizontalBase(id="ast-refresh-actions"):
                yield _ButtonBase("Close", id="ast-refresh-close", classes="raised-button dialog-button")

    def on_mount(self) -> None:
        self.query_one("#ast-refresh-close", _ButtonBase).focus()
        threading.Thread(target=self._run_refresh, daemon=True).start()

    def on_button_pressed(self, event: _ButtonBase.Pressed) -> None:
        if event.button.id == "ast-refresh-close":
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
                self.query_one("#ast-refresh-activity", _CompatStatic).update(part)
            elif part == "":
                self._status_lines.append("")
            else:
                self._status_lines.append(part)
                self._activity_line = None
                self.query_one("#ast-refresh-activity", _CompatStatic).update("")
        self.query_one("#ast-refresh-status", _CompatStatic).update(self._render_status_text())

    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None:
        try:
            self.app.call_from_thread(callback, *args, **kwargs)
        except (AttributeError, RuntimeError, _NoActiveAppError):
            # There is no running app to marshal onto, so the callback stays
            # on the worker thread. Running it here would touch widgets off
            # the UI thread, which is what this hop exists to prevent.
            _LOGGER.debug("Skipping UI callback %r: no running app to dispatch to", callback)

    def _emit_status(self, *parts: str | None) -> None:
        rendered_parts = [str(part) for part in parts if part is not None]
        if not rendered_parts:
            return
        message = " ".join(part.strip() for part in rendered_parts) if len(rendered_parts) > 1 else rendered_parts[0]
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
            _LOGGER.info("Parser AST cache refresh finished after the modal was closed (ok=%s)", ok)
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
            self._call_on_ui(self._update_status, f"Parser AST cache refresh failed: {exc}")
        finally:
            self._call_on_ui(self._finish_refresh, ok=refresh_ok, exc=refresh_exception)


class _MenubarWidgetImpl(_VerticalBase):
    """A flat horizontal bar of action buttons (no dropdowns)."""

    def __init__(
        self,
        menus: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(id="menubar")
        self._menu_items = menus or []

    def compose(self) -> _ComposeResult:
        with _HorizontalBase(id="menubar-actions"):
            for label, action_id in self._menu_items:
                yield _ButtonBase(label, id=action_id, classes="menubar-button")


_InteractionPane = _InteractionPaneImpl
_HelpScreen = _HelpScreenImpl
_ErrorScreen = _ErrorScreenImpl
_ConfirmScreen = _ConfirmScreenImpl
_NumberPromptScreen = _NumberPromptScreenImpl
_FileBrowserScreen = _FileBrowserScreenImpl
_ProjectPickerScreen = _ProjectPickerScreenImpl
_AstRefreshModalScreen = _AstRefreshModalScreenImpl
_MenubarWidget = _MenubarWidgetImpl
