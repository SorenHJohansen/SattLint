from __future__ import annotations

import asyncio
import io
import logging
import os
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeGuard, overload

from rich.console import Console
from rich.rule import Rule
from rich.text import Text
from textual import constants as _textual_constants
from textual.containers import VerticalScroll
from textual.css.query import NoMatches, WrongType
from textual.widgets import Static

from ..application.interaction import MenuInteraction
from ..config.types import ConfigDict
from ..project.root_order import ordered_roots
from ..project.targets import ProjectTargetCandidate, scan_project_target_candidates

if TYPE_CHECKING:
    from textual.app import ComposeResult
    from textual.visual import VisualType
    from textual.widget import Widget

log = logging.getLogger(__name__)

#: The value a modal hands back: a menu key or prompt text, a confirmation, or
#: ``None`` when the request ended without a choice.
type _InteractionResponse = str | bool | None

APP_SHELL_BINDINGS: list[tuple[str, str, str]] = [
    ("ctrl+1", "show_analyze", "Analyze"),
    ("ctrl+2", "show_results", "Results"),
    ("ctrl+3", "show_setup", "Configuration Settings"),
    ("ctrl+4", "show_settings", "App Settings"),
    ("ctrl+5", "show_output", "Change Review"),
    ("ctrl+6", "show_plugins", "Plugins"),
    ("escape", "cancel_run", "Cancel run"),
    ("ctrl+c", "copy_output", "Copy log"),
    ("tab", "focus_next_control", "Next"),
    ("shift+tab", "focus_previous_control", "Prev"),
]

_COLOR_SYSTEM_ENV = "TEXTUAL_COLOR_SYSTEM"

# Prefer 24-bit color for the Textual shell unless the caller explicitly
# overrides it. Textual reads the environment once into a module constant when
# it is first imported, which can happen before this package, so set the
# constant the app reads as well.
_COLOR_SYSTEM = os.environ.setdefault(_COLOR_SYSTEM_ENV, "truecolor")
_textual_constants.COLOR_SYSTEM = _COLOR_SYSTEM


class _CompatStatic(Static):
    def __init__(
        self,
        content: VisualType = "",
        *,
        expand: bool = False,
        shrink: bool = False,
        markup: bool = False,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        # Static parses Rich markup by default, and the UI feeds it
        # untrusted text such as exception messages, project paths, and file
        # names. A bracketed message would lose text or raise MarkupError
        # exactly when the error dialog is needed, so plain text is the
        # default here. Callers that want markup pass ``markup=True``.
        super().__init__(
            content,
            expand=expand,
            shrink=shrink,
            markup=markup,
            name=name,
            id=id,
            classes=classes,
            disabled=disabled,
        )

    @property
    def renderable(self) -> VisualType:
        return self.content


class _SessionOutputLog(VerticalScroll):
    """The Run log: selectable text in a scroll container, like the other panes.

    The log keeps the text it was asked to display in a single ``Static`` so
    text selection goes through the same path as the analyzer detail and the
    other read-only boxes. Output is appended to a ``Text`` and flushed once per
    event-loop turn so a burst of lines does not re-render the pane per line.
    """

    def __init__(self, *, id: str | None = None, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._plain_text_parts: list[str] = []
        self._content = Text()
        self._flush_scheduled = False
        self._follow = True
        self.read_only = True

    def compose(self) -> ComposeResult:
        yield _CompatStatic("", id="output-text")

    def on_mount(self) -> None:
        self._flush()

    @property
    def text(self) -> str:
        return "".join(self._plain_text_parts)

    @property
    def selected_text(self) -> str:
        try:
            text_widget = self.query_one("#output-text", _CompatStatic)
        except (NoMatches, WrongType):
            return ""
        selection = text_widget.text_selection
        if selection is None:
            return ""
        extracted = text_widget.get_selection(selection)
        return "" if extracted is None else extracted[0]

    def append_plain_text(self, text: str) -> None:
        if text:
            self._plain_text_parts.append(text)

    def write(self, content: object, *, scroll_end: bool | None = None) -> None:
        self._follow = self.is_vertical_scroll_end
        self._append_renderable(content)
        self._schedule_flush()

    def clear(self) -> None:
        self._content = Text()
        self._plain_text_parts.clear()
        self._flush_scheduled = False
        self._flush()

    def _append_renderable(self, content: object) -> None:
        text = self._content
        if text.plain and not text.plain.endswith("\n"):
            text.append("\n")
        if isinstance(content, Rule):
            text.append_text(self._rule_text(content))
        elif isinstance(content, Text):
            text.append_text(content)
        elif isinstance(content, str):
            text.append(content)

    def _rule_text(self, rule: Rule) -> Text:
        width = max(self.content_size.width or self.size.width or 80, 20)
        console = Console(width=width, legacy_windows=False)
        rendered = Text()
        for segment in console.render(rule, console.options.update(width=width)):
            rendered.append(segment.text, segment.style)
        rendered.rstrip()
        return rendered

    def _schedule_flush(self) -> None:
        if not self.is_mounted or self._flush_scheduled:
            return
        self._flush_scheduled = True
        self.call_later(self._flush)

    def _flush(self) -> None:
        self._flush_scheduled = False
        try:
            text_widget = self.query_one("#output-text", _CompatStatic)
        except (NoMatches, WrongType):
            return
        text_widget.update(self._content)
        if self._follow:
            self.call_after_refresh(self._scroll_to_end_if_following)

    def _scroll_to_end_if_following(self) -> None:
        if self._follow:
            self.scroll_end(animate=False)


class _QueryHost(Protocol):
    """The DOM-node surface this module relies on for widget lookups."""

    @overload
    def query_exactly_one(self, selector: str) -> Widget: ...

    @overload
    def query_exactly_one[WidgetT](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...


@overload
def _query_required(widget_owner: _QueryHost, selector: str) -> Widget: ...


@overload
def _query_required[WidgetT: Widget](
    widget_owner: _QueryHost, selector: str, expected_type: type[WidgetT]
) -> WidgetT: ...


def _query_required[WidgetT: Widget](
    widget_owner: _QueryHost, selector: str, expected_type: type[WidgetT] | None = None
) -> Widget:
    if expected_type is None:
        return widget_owner.query_exactly_one(selector)
    return widget_owner.query_exactly_one(selector, expected_type)


DEFAULT_SHELL_TITLE = "SattLint"
_ANALYZER_LIST_ID_PREFIX = "analyze-section-"

#: A minimal stylesheet for an installation whose package data is incomplete.
#: Textual runs with its own defaults, so the shell must not fail to import over
#: a missing file; this keeps the screen background and text readable.
DEFAULT_SHELL_CSS = """Screen {
    background: $background;
    color: $foreground;
}
"""


def load_shell_css(css_path: Path | None = None) -> str:
    """Read the packaged shell stylesheet, or return the fallback.

    A wheel built without its package data, or a trimmed installation, can be
    missing ``app_textual.tcss``. The shell then loses its authored layout but
    still starts, which is preferable to failing at import time.
    """
    path = css_path if css_path is not None else Path(__file__).with_name("app_textual.tcss")
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        log.warning("Shell stylesheet %s is missing; using the minimal fallback.", path)
        return DEFAULT_SHELL_CSS


MENU_DEFINITIONS: list[tuple[str, str]] = [
    ("Open Configuration", "menu-file-open-project"),
    ("New Configuration", "menu-file-new-project"),
    ("Help", "menu-help"),
    ("Quit", "action-quit"),
]

NO_PROJECT_NOTICE = (
    "No configuration is open.\n\n"
    "Use Open Configuration or New Configuration in the top bar to load or create a "
    "configuration before analyzing, viewing results, or changing the configuration settings."
)
TEXTUAL_SHELL_CSS = load_shell_css()


@dataclass(frozen=True)
class _ShellViewState:
    action_id: str
    title: str
    description: str
    note: str


#: The Setup view's candidate shape is the shared project target candidate.
_SetupTargetCandidate = ProjectTargetCandidate


@dataclass(frozen=True)
class _MenuOption:
    key: str
    label: str
    description: str = ""


@dataclass
class InteractionRequest:
    """Represents one modal interaction request flowing through the Textual bridge."""

    kind: str
    title: str | None = None
    options: tuple[_MenuOption, ...] = ()
    message: str | None = None
    default: str | None = None
    intro: str | None = None
    note: str | None = None
    numeric: bool = False
    response: _InteractionResponse = None
    cancelled: bool = False
    result_future: Future[_InteractionResponse] = field(default_factory=Future[_InteractionResponse], repr=False)


class TextualInteractionBridge:
    """Adapts the shared CLI interaction protocol onto the Textual request/response UI."""

    def __init__(self, *, submit_request_fn: Callable[[InteractionRequest], None]) -> None:
        self._submit_request_fn = submit_request_fn

    def _request(self, request: InteractionRequest) -> _InteractionResponse:
        try:
            self._submit_request_fn(request)
        except BaseException as exc:
            if not request.result_future.done():
                request.result_future.set_exception(exc)
            raise
        return request.result_future.result()

    async def _request_async(self, request: InteractionRequest) -> _InteractionResponse:
        try:
            self._submit_request_fn(request)
        except BaseException as exc:
            if not request.result_future.done():
                request.result_future.set_exception(exc)
            raise
        return await asyncio.wrap_future(request.result_future)

    def as_menu_interaction(self) -> MenuInteraction:
        return MenuInteraction(
            choose_menu_option=self.choose_menu_option,
            prompt=self.prompt,
            confirm=self.confirm,
            pause=self.pause,
        )

    def choose_menu_option(
        self,
        title: str,
        options: list[_MenuOption] | tuple[_MenuOption, ...],
        *,
        intro: str | None = None,
        note: str | None = None,
    ) -> str:
        response = self._request(
            InteractionRequest(
                kind="menu",
                title=title,
                options=tuple(options),
                intro=intro,
                note=note,
            )
        )
        return str(response or "")

    async def choose_menu_option_async(
        self,
        title: str,
        options: list[_MenuOption] | tuple[_MenuOption, ...],
        *,
        intro: str | None = None,
        note: str | None = None,
    ) -> str:
        response = await self._request_async(
            InteractionRequest(
                kind="menu",
                title=title,
                options=tuple(options),
                intro=intro,
                note=note,
            )
        )
        return str(response or "")

    def prompt(self, message: str, default: str | None = None) -> str:
        response = self._request(InteractionRequest(kind="prompt", message=message, default=default))
        if response is None:
            return default or ""
        return str(response)

    async def prompt_async(self, message: str, default: str | None = None) -> str:
        response = await self._request_async(InteractionRequest(kind="prompt", message=message, default=default))
        if response is None:
            return default or ""
        return str(response)

    def confirm(self, message: str) -> bool:
        return bool(self._request(InteractionRequest(kind="confirm", message=message)))

    async def confirm_async(self, message: str) -> bool:
        return bool(await self._request_async(InteractionRequest(kind="confirm", message=message)))

    def pause(self) -> None:
        return None

    async def pause_async(self) -> None:
        return None


class _TextualOutput(io.TextIOBase):
    def __init__(self, *, emit_text_fn: Callable[[str], None]) -> None:
        self._emit_text_fn = emit_text_fn

    def write(self, text: str) -> int:
        if text:
            self._emit_text_fn(text)
        return len(text)

    def flush(self) -> None:
        return None


def _menu_option_keys(options: tuple[_MenuOption, ...]) -> tuple[str, ...]:
    return tuple(option.key.strip().casefold() for option in options if option.key)


def advance_menu_choice_buffer(
    current_buffer: str, typed_key: str, option_keys: tuple[str, ...]
) -> tuple[str, str | None]:
    key = typed_key.casefold()
    candidate = f"{current_buffer}{key}"

    def _match_prefix(value: str) -> bool:
        return any(option_key.startswith(value) for option_key in option_keys)

    if _match_prefix(candidate):
        exact_match = candidate in option_keys
        has_longer_match = any(
            option_key.startswith(candidate) and option_key != candidate for option_key in option_keys
        )
        if exact_match and not has_longer_match:
            return "", candidate
        return candidate, None

    if _match_prefix(key):
        exact_match = key in option_keys
        has_longer_match = any(option_key.startswith(key) and option_key != key for option_key in option_keys)
        if exact_match and not has_longer_match:
            return "", key
        return key, None

    return current_buffer, None


def interaction_ledger_text(request: InteractionRequest, choice_buffer: str = "") -> str:
    if request.kind == "menu":
        prefix = f"Current choice: {choice_buffer}  " if choice_buffer else ""
        return (
            f"{prefix}Type a menu key and press Enter. Multi-digit choices are supported. "
            "Backspace edits, Esc goes back, Tab moves focus."
        )
    if request.kind == "prompt":
        return "Type your response. Enter submits, Esc cancels, Tab moves focus."
    if request.kind == "confirm":
        return "Press Y for yes, N or Esc for no, or Tab to move between buttons."
    return "Press Enter, Space, or Esc to continue."


def resolve_shell_title(app_or_title: object | None) -> str:
    if isinstance(app_or_title, str):
        title = app_or_title.strip()
    else:
        title = str(getattr(app_or_title, "title", "") or "").strip()
    return title or DEFAULT_SHELL_TITLE


def _stringify_value(value: object | None) -> str:
    return "" if value is None else str(value)


def _is_object_list(value: object | None) -> TypeGuard[list[object]]:
    """Narrow an untyped config value to a list whose elements are only read."""
    return isinstance(value, list)


def _stringify_list_values(values: object | None) -> tuple[str, ...]:
    if not _is_object_list(values):
        return ()
    result: list[str] = []
    for item in values:
        text = _stringify_value(item).strip()
        if text:
            result.append(text)
    return tuple(result)


def _config_directory_paths(cfg: ConfigDict) -> tuple[Path, ...]:
    other_dirs = cfg.get("other_lib_dirs", [])
    values = [
        _stringify_value(cfg.get("program_dir", "")),
        *(_stringify_value(value) for value in other_dirs),
        _stringify_value(cfg.get("ABB_lib_dir", "")),
    ]
    roots = [Path(text).expanduser() for value in values if (text := value.strip())]
    return ordered_roots(roots)


def discover_setup_target_candidates(cfg: ConfigDict) -> tuple[_SetupTargetCandidate, ...]:
    """Discover units through the one shared project target scan."""
    return scan_project_target_candidates(cfg)


# The sibling UI modules import these helpers and widget classes, which per-file
# unused analysis cannot see. Listing them here states the module's real surface.
__all__ = [
    "APP_SHELL_BINDINGS",
    "DEFAULT_SHELL_CSS",
    "DEFAULT_SHELL_TITLE",
    "MENU_DEFINITIONS",
    "NO_PROJECT_NOTICE",
    "TEXTUAL_SHELL_CSS",
    "_ANALYZER_LIST_ID_PREFIX",
    "InteractionRequest",
    "TextualInteractionBridge",
    "_CompatStatic",
    "_InteractionResponse",
    "_MenuOption",
    "_QueryHost",
    "_SessionOutputLog",
    "_SetupTargetCandidate",
    "_ShellViewState",
    "_TextualOutput",
    "_config_directory_paths",
    "_menu_option_keys",
    "_query_required",
    "_stringify_list_values",
    "_stringify_value",
    "advance_menu_choice_buffer",
    "discover_setup_target_candidates",
    "interaction_ledger_text",
    "load_shell_css",
    "resolve_shell_title",
]
