# pyright: reportPrivateUsage=false
# The Analyze mixin shares the private widget classes, the analyzer list id
# prefix, the shared query protocol and helpers (_QueryHost, _query_required,
# _stringify_value), and the label/value renderable (_label_value_renderable)
# with its sibling UI modules by design.

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from weakref import WeakKeyDictionary

from rich.segment import Segment
from rich.text import Text
from textual.containers import Vertical
from textual.css.query import NoMatches, WrongType
from textual.strip import Strip
from textual.widgets import SelectionList
from textual.widgets.option_list import OptionDoesNotExist

from ..application.analyze import no_analyzer_selection_message
from ..application.cancellation import AnalysisCancellation
from ..config.review_paths import review_output_dir_location
from ..config.types import ConfigDict
from ..core.progress import AnalysisProgressEvent
from ..utils.terminal_text import sanitize_terminal_text
from ._app_textual_actions import _label_value_renderable
from ._app_textual_shared import (
    _ANALYZER_LIST_ID_PREFIX,
    NO_PROJECT_NOTICE,
    _CompatStatic,
    _query_required,
    _QueryHost,
    _stringify_value,
)
from ._app_textual_widgets import _FileBrowserScreen

if TYPE_CHECKING:
    from textual.widget import Widget

    from ..application.change_review import ChangeReviewOutcome


class _AnalyzerSelectionList(SelectionList[str]):
    """A selection list that marks only selected analyzers.

    Textual's selection list always draws an ``X`` inside its toggle button,
    selected or not. That reads as "selected" when it is not, so the analyzer
    list replaces the inner glyph with a checkmark for selected rows and a
    blank for the rest.
    """

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        _, scroll_y = self.scroll_offset
        index = scroll_y + y
        try:
            option = self.get_option_at_index(index)
        except OptionDoesNotExist:
            return strip
        selected = option.value in self._selected
        segments = list(strip)
        if len(segments) >= 4:
            inner = segments[1]
            segments[1] = Segment("✓" if selected else " ", style=inner.style)
        return Strip(segments, strip.cell_length)


_SELECTION_LIST_TYPE: type[_AnalyzerSelectionList] = _AnalyzerSelectionList

#: The options each analyzer selection list was last built from. Keyed by the
#: widget, so an entry disappears together with its list, and comparing the
#: stored options is what keeps an unchanged refresh from resetting the list's
#: scroll position.
_ANALYZE_OPTIONS_CACHE: WeakKeyDictionary[SelectionList[str], list[tuple[str, str, bool]]] = WeakKeyDictionary()


class _AnalyzerSpecLike(Protocol):
    """The analyzer metadata the Select view reads from the registry."""

    @property
    def key(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def category(self) -> str: ...


@dataclass(frozen=True)
class _AnalyzerSectionSpec:
    """The single section the analyzer list shows."""

    section_id: str
    label: str
    description: str


@dataclass(frozen=True)
class _AnalyzerItem:
    """A single selectable analyzer sourced straight from the registry."""

    entry_id: str
    label: str
    description: str
    category: str
    scope: str = "per-target"
    source: str = "Built-in analyzer"
    slow: bool = False


#: Fallback for the run-result collections the Analyze view reads by duck
#: typing. The annotation keeps the fallback typed instead of collapsing to the
#: empty-tuple type, which would make the loop bodies unreachable.
_NO_RUN_ITEMS: tuple[object, ...] = ()


class _StartupFocusHost(Protocol):
    """The shell seams the startup focus helper acts on."""

    _suppress_analyze_events: bool

    def query_one[WidgetT: Widget](self, selector: str, expect_type: type[WidgetT]) -> WidgetT: ...
    def call_after_refresh(self, callback: Callable[..., object], *args: object) -> bool: ...
    def set_focus(self, widget: Widget | None) -> None: ...


class _AnalyzeHost(_QueryHost, Protocol):
    """The app state and seams the Analyze helpers act on."""

    _cfg: ConfigDict
    _project_path: Path | None
    _project: object | None
    _migration_required: bool
    _dirty: bool
    _analyzer_save_failed: bool
    _last_review_output_dir: Path | None
    _last_review_outcome: ChangeReviewOutcome | None
    _analysis_handlers: dict[str, Callable[..., object]]
    _analyze_focused_entry_id: str | None
    _analyze_selected_entry_ids: set[str]
    _analyze_help_entry_id: str | None
    _suppress_analyze_events: bool
    _plugins_restart_required: bool
    _plugins_operation_running: bool

    @property
    def _get_enabled_analyzers_fn(self) -> Callable[[], Sequence[_AnalyzerSpecLike]] | None: ...

    def _write_output(self, text: str) -> None: ...
    def _emit_output_from_thread(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None: ...
    def push_screen[ScreenResultT](
        self,
        screen: object,
        callback: Callable[[ScreenResultT | None], None] | None = None,
    ) -> object: ...
    def _refresh_view(self) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _activate_view(self, view_name: str) -> None: ...
    def _invalidate_results_run_cache(self) -> None: ...
    def _project_loaded(self) -> bool: ...
    def _setup_has_targets(self) -> bool: ...
    def _configured_target_names(self) -> Sequence[str]: ...
    def _targets_action_allowed(self, action_text: str) -> bool: ...
    def _receive_analysis_progress(self, event: AnalysisProgressEvent) -> None: ...
    def _start_action(
        self,
        label: str,
        action_fn: Callable[..., None],
        *,
        action_id: str,
        marks_dirty: bool = False,
        clear_dirty_on_success: bool = False,
        cancellable: bool = False,
    ) -> None: ...

    # The helpers below live in this module; they are part of the host surface
    # because the other helpers call them through ``self``.
    def _sync_analyze_selection_from_selection_list(self, selection_list: _AnalyzerSelectionList) -> bool: ...
    def _selection_list_highlighted_entry_id(self, selection_list: _AnalyzerSelectionList) -> str | None: ...
    def _refresh_analyzer_detail(self) -> None: ...
    def _show_analyzer_detail_placeholder(self) -> None: ...
    def _available_analyzer_items(self) -> tuple[_AnalyzerItem, ...]: ...
    def _analyzer_items(self) -> tuple[_AnalyzerItem, ...]: ...
    def _analyzer_section_groups(self) -> tuple[tuple[_AnalyzerSectionSpec, tuple[_AnalyzerItem, ...]], ...]: ...
    def _analyzer_entry_ids(self) -> tuple[str, ...]: ...
    def _ordered_analyzer_entry_ids(self) -> tuple[str, ...]: ...
    def _analyzer_entry(self, entry_id: str | None) -> _AnalyzerItem | None: ...
    def _normalize_analyze_state(self) -> None: ...
    def _ordered_selected_analyze_entry_ids(self) -> tuple[str, ...]: ...
    def _selected_analyzer_keys(self) -> tuple[str, ...]: ...
    def _analyze_section_list_id(self, section_id: str) -> str: ...
    def _analyze_section_id_from_list(self, selection_list: _AnalyzerSelectionList) -> str | None: ...
    def _update_analyze_selection_list(
        self, selection_list: _AnalyzerSelectionList, items: tuple[_AnalyzerItem, ...]
    ) -> None: ...
    def _refresh_analyze_target_warning(self) -> None: ...
    def _refresh_analyze_list(self) -> None: ...
    def _analyzer_entry_description(self, item: _AnalyzerItem | None) -> str: ...
    def _analyzer_detail_renderable(self, item: _AnalyzerItem | None) -> Text: ...
    def _execute_analyzers(
        self,
        selected_keys: tuple[str, ...],
        *,
        cfg: ConfigDict | None = None,
        project_path: str | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> None: ...
    def _persist_analyzer_selection(self) -> bool: ...
    def _persist_project(self, *, report_errors: bool = True, schedule_prewarm: bool = True) -> bool: ...
    def _finish_analysis_run(self, result: object) -> None: ...
    def _refresh_analysis_duration_model(self) -> None: ...
    def _request_results_run_selection(self, run_id: str) -> None: ...
    def _apply_change_review_outcome(self, outcome: ChangeReviewOutcome) -> None: ...
    def _refresh_change_review_label(self) -> None: ...
    def _execute_generate_change_review(
        self,
        cfg: ConfigDict | None = None,
        targets: Sequence[str] | None = None,
        *,
        output_dir: Path | None = None,
    ) -> None: ...


def on_selection_list_selection_toggled(self: _AnalyzeHost, event: SelectionList.SelectionToggled[str]) -> None:
    if self._suppress_analyze_events:
        return
    selection_list = cast(_AnalyzerSelectionList, event.selection_list)
    if not self._sync_analyze_selection_from_selection_list(selection_list):
        return
    highlighted_entry_id = self._selection_list_highlighted_entry_id(selection_list)
    if highlighted_entry_id is not None:
        self._analyze_focused_entry_id = highlighted_entry_id
    self._refresh_analyzer_detail()
    self._persist_analyzer_selection()
    self._refresh_shell_state()


def on_selection_list_selection_highlighted(self: _AnalyzeHost, event: SelectionList.SelectionHighlighted[str]) -> None:
    if self._suppress_analyze_events:
        return
    selection_list = cast(_AnalyzerSelectionList, event.selection_list)
    if not bool(getattr(selection_list, "has_focus", False)):
        return
    highlighted_entry_id = self._selection_list_highlighted_entry_id(selection_list)
    if highlighted_entry_id is None or highlighted_entry_id == self._analyze_focused_entry_id:
        return
    self._analyze_focused_entry_id = highlighted_entry_id
    self._refresh_analyzer_detail()
    self._refresh_shell_state()


def _focus_startup_control(self: _StartupFocusHost) -> None:
    try:
        selection_list: _AnalyzerSelectionList = self.query_one(
            f"#{_ANALYZER_LIST_ID_PREFIX}analyzers", _SELECTION_LIST_TYPE
        )
    except (NoMatches, WrongType):
        # No analyzers (no project open): do not leave focus on the menubar.
        # Defer past mount so Textual's initial auto-focus cannot override it.
        self.call_after_refresh(self.set_focus, None)
        return
    self._suppress_analyze_events = True
    try:
        selection_list.focus()
    finally:
        self._suppress_analyze_events = False


def _available_analyzer_items(self: _AnalyzeHost) -> tuple[_AnalyzerItem, ...]:
    get_analyzers_fn = self._get_enabled_analyzers_fn
    if get_analyzers_fn is None:
        return ()
    analyzers_obj = get_analyzers_fn()
    raw_items: list[_AnalyzerSpecLike]
    if isinstance(analyzers_obj, list):
        raw_items = analyzers_obj
    elif isinstance(analyzers_obj, tuple):
        raw_items = list(analyzers_obj)
    else:
        return ()
    items: list[_AnalyzerItem] = []
    for raw in raw_items:
        key = _stringify_value(getattr(raw, "key", "")).strip()
        if not key:
            continue
        name = _stringify_value(getattr(raw, "name", "")).strip() or _pretty_analyzer_key(key)
        description = _stringify_value(getattr(raw, "description", "")).strip()
        category = _stringify_value(getattr(raw, "category", "")).strip() or "correctness"
        scope = _stringify_value(getattr(raw, "scope", "")).strip() or "per-target"
        slow = getattr(raw, "slow", False) is True
        plugin = getattr(raw, "plugin", None)
        source = "Built-in analyzer"
        if plugin is not None:
            distribution = _stringify_value(getattr(plugin, "distribution", "")).strip()
            version = _stringify_value(getattr(plugin, "version", "")).strip()
            source = f"Plugin ({distribution} {version})".strip()
        items.append(_AnalyzerItem(key, name, description, category, scope, source, slow))
    return tuple(items)


def _pretty_analyzer_key(key: str) -> str:
    return key.replace("-", " ").title()


def _analyzer_items(self: _AnalyzeHost) -> tuple[_AnalyzerItem, ...]:
    return self._available_analyzer_items()


def _analyzer_section_groups(
    self: _AnalyzeHost,
) -> tuple[tuple[_AnalyzerSectionSpec, tuple[_AnalyzerItem, ...]], ...]:
    items = self._analyzer_items()
    if not items:
        return ()
    ordered: list[_AnalyzerItem] = list(items)
    ordered.sort(key=lambda item: (item.category, item.label.casefold()))
    return ((_analyzers_section_spec(), tuple(ordered)),)


def _analyzers_section_spec() -> _AnalyzerSectionSpec:
    return _AnalyzerSectionSpec(
        section_id="analyzers",
        label="Analyzers",
        description="Select analyzers to run. Changes save automatically.",
    )


def _analyzer_entry_ids(self: _AnalyzeHost) -> tuple[str, ...]:
    return tuple(item.entry_id for _section, items in self._analyzer_section_groups() for item in items)


def _ordered_analyzer_entry_ids(self: _AnalyzeHost) -> tuple[str, ...]:
    """Every available analyzer, in the order the analyzer list shows."""
    items = list(self._available_analyzer_items())
    items.sort(key=lambda item: (item.category, item.label.casefold(), item.entry_id))
    return tuple(item.entry_id for item in items)


def _analyzer_entry(self: _AnalyzeHost, entry_id: str | None) -> _AnalyzerItem | None:
    if entry_id is None:
        return None
    for item in self._available_analyzer_items():
        if item.entry_id == entry_id:
            return item
    return None


def _normalize_analyze_state(self: _AnalyzeHost) -> None:
    self._analyze_selected_entry_ids.intersection_update(self._ordered_analyzer_entry_ids())
    visible_entry_ids = self._analyzer_entry_ids()
    if self._analyze_focused_entry_id not in visible_entry_ids:
        self._analyze_focused_entry_id = visible_entry_ids[0] if visible_entry_ids else None


def _seed_analyze_selection(self: _AnalyzeHost, keys: Sequence[str]) -> None:
    """Preselect the analyzers a configuration names, dropping unknown keys."""
    available = set(self._ordered_analyzer_entry_ids())
    self._analyze_selected_entry_ids.clear()
    self._analyze_selected_entry_ids.update(key for key in keys if key in available)


def _ordered_selected_analyze_entry_ids(self: _AnalyzeHost) -> tuple[str, ...]:
    self._normalize_analyze_state()
    return tuple(
        entry_id for entry_id in self._ordered_analyzer_entry_ids() if entry_id in self._analyze_selected_entry_ids
    )


def _selected_analyzer_keys(self: _AnalyzeHost) -> tuple[str, ...]:
    return tuple(self._ordered_selected_analyze_entry_ids())


def _analyze_section_list_id(self: _AnalyzeHost, section_id: str) -> str:
    return f"{_ANALYZER_LIST_ID_PREFIX}{section_id}"


def _analyze_section_id_from_list(self: _AnalyzeHost, selection_list: _AnalyzerSelectionList) -> str | None:
    widget_id = _stringify_value(selection_list.id)
    if not widget_id.startswith(_ANALYZER_LIST_ID_PREFIX):
        return None
    return widget_id[len(_ANALYZER_LIST_ID_PREFIX) :]


def _selection_list_highlighted_entry_id(self: _AnalyzeHost, selection_list: _AnalyzerSelectionList) -> str | None:
    section_id = self._analyze_section_id_from_list(selection_list)
    if section_id is None:
        return None
    highlighted_index = selection_list.highlighted
    if highlighted_index is None or highlighted_index < 0:
        return None
    try:
        option = selection_list.get_option_at_index(highlighted_index)
    except OptionDoesNotExist:
        return None
    value = _stringify_value(option.value).strip()
    return value or None


def _sync_analyze_selection_from_selection_list(self: _AnalyzeHost, selection_list: _AnalyzerSelectionList) -> bool:
    section_id = self._analyze_section_id_from_list(selection_list)
    if section_id is None:
        return False
    section_entry_ids = {item.entry_id for item in self._analyzer_items()}
    selected_ids = {_stringify_value(value).strip() for value in selection_list.selected}
    selected_ids.discard("")
    self._analyze_selected_entry_ids.difference_update(section_entry_ids)
    self._analyze_selected_entry_ids.update(selected_ids)
    return True


def _analyzer_option_label(item: _AnalyzerItem) -> str:
    return f"{item.label} (slow)" if item.slow else item.label


def _update_analyze_selection_list(
    self: _AnalyzeHost,
    selection_list: _AnalyzerSelectionList,
    items: tuple[_AnalyzerItem, ...],
) -> None:
    options = [
        (_analyzer_option_label(item), item.entry_id, item.entry_id in self._analyze_selected_entry_ids)
        for item in items
    ]
    desired_selected = {item.entry_id for item in items if item.entry_id in self._analyze_selected_entry_ids}
    if _ANALYZE_OPTIONS_CACHE.get(selection_list) == options and set(selection_list.selected) == desired_selected:
        # The visible list did not change, so leave its scroll position alone.
        return
    selection_list.clear_options()
    selection_list.add_options(options)
    _ANALYZE_OPTIONS_CACHE[selection_list] = options
    if items:
        highlighted_index = 0
        if self._analyze_focused_entry_id is not None:
            for index, item in enumerate(items):
                if item.entry_id == self._analyze_focused_entry_id:
                    highlighted_index = index
                    break
        selection_list.highlighted = highlighted_index


def _refresh_analyze_target_warning(self: _AnalyzeHost) -> None:
    """Show why analyses cannot run while no target is configured."""
    try:
        warning = _query_required(self, "#analyze-targets-warning", _CompatStatic)
    except (NoMatches, WrongType):
        return
    warning.set_class(not self._project_loaded() or self._setup_has_targets(), "is-hidden")


def _refresh_analyze_list(self: _AnalyzeHost) -> None:
    container = _query_required(self, "#analyze-list-host", Vertical)

    if not self._project_loaded():
        for child in list(container.children):
            child.remove()
        container.mount(_CompatStatic(NO_PROJECT_NOTICE, classes="browser-empty-state"))
        return

    self._suppress_analyze_events = True
    try:
        self._normalize_analyze_state()
        section_groups = self._analyzer_section_groups()
        if not section_groups:
            for child in list(container.children):
                child.remove()
            container.mount(
                _CompatStatic(
                    "No analyzers are available in the current Textual session.",
                    classes="browser-empty-state",
                )
            )
            return

        section, items = section_groups[0]
        expected_list_id = self._analyze_section_list_id(section.section_id)
        existing_matching = [child for child in container.children if _stringify_value(child.id) == expected_list_id]
        if existing_matching:
            selection_list: _AnalyzerSelectionList = _query_required(self, f"#{expected_list_id}", _SELECTION_LIST_TYPE)
            title_text = section.label
            try:
                title_widget = _query_required(self, "#analyze-section-title", _CompatStatic)
            except (NoMatches, WrongType):
                title_widget = None
            if title_widget is None:
                container.mount(
                    _CompatStatic(title_text, id="analyze-section-title", classes="browser-section-title"),
                    before=selection_list,
                )
            else:
                title_widget.update(title_text)
            self._update_analyze_selection_list(selection_list, items)
        else:
            for child in list(container.children):
                child.remove()
            container.mount(_CompatStatic(section.label, id="analyze-section-title", classes="browser-section-title"))
            if section.description:
                container.mount(_CompatStatic(section.description, classes="analyze-section-note"))
            selection_list = _AnalyzerSelectionList(
                *[
                    (_analyzer_option_label(item), item.entry_id, item.entry_id in self._analyze_selected_entry_ids)
                    for item in items
                ],
                id=expected_list_id,
                classes="analyze-list",
            )
            if items:
                highlighted_index = 0
                if self._analyze_focused_entry_id is not None:
                    for index, item in enumerate(items):
                        if item.entry_id == self._analyze_focused_entry_id:
                            highlighted_index = index
                            break
                selection_list.highlighted = highlighted_index
            container.mount(selection_list)
    finally:
        self._suppress_analyze_events = False


def _analyzer_entry_description(self: _AnalyzeHost, item: _AnalyzerItem | None) -> str:
    if item is None:
        return "Select an analyzer to see what it reports."
    return item.description or "No description available."


def _analyzer_detail_renderable(self: _AnalyzeHost, item: _AnalyzerItem | None) -> Text:
    """The read-only text the Analyze detail area shows for one analyzer."""
    description = self._analyzer_entry_description(item)
    if item is None:
        return Text(description)
    text = _label_value_renderable("Analyzer", item.label)
    text.append("\n")
    text.append_text(_label_value_renderable("Key", item.entry_id))
    if item.category:
        text.append("\n")
        text.append_text(_label_value_renderable("Category", item.category))
    text.append("\n")
    text.append_text(_label_value_renderable("Scope", item.scope))
    if item.slow:
        text.append("\n")
        text.append_text(_label_value_renderable("Slow", "yes"))
    text.append("\n")
    text.append_text(_label_value_renderable("Source", item.source))
    if description:
        text.append("\n\n")
        text.append_text(_label_value_renderable("Description", description))
    return text


def _refresh_analyzer_detail(self: _AnalyzeHost) -> None:
    """Show the focused analyzer in the read-only detail area."""
    self._normalize_analyze_state()
    try:
        detail = _query_required(self, "#analyze-detail", _CompatStatic)
    except (NoMatches, WrongType):
        return
    focused_entry = self._analyzer_entry(self._analyze_focused_entry_id)
    focused_entry_id = None if focused_entry is None else focused_entry.entry_id
    if focused_entry_id is not None and focused_entry_id == self._analyze_help_entry_id:
        return
    self._analyze_help_entry_id = focused_entry_id
    detail.update(self._analyzer_detail_renderable(focused_entry))


def _show_analyzer_detail_placeholder(self: _AnalyzeHost) -> None:
    """Reset the detail area to its no-analyzer guidance.

    Clearing the selection leaves the list's highlight where it was, so the
    detail area would otherwise keep describing the last focused analyzer.
    """
    try:
        detail = _query_required(self, "#analyze-detail", _CompatStatic)
    except (NoMatches, WrongType):
        return
    self._analyze_help_entry_id = None
    detail.update(self._analyzer_detail_renderable(None))


def _run_selected_analyzers(self: _AnalyzeHost) -> None:
    if self._plugins_restart_required:
        self.set_status("Plugins changed. Restart SattLint before running another analysis.", "warning")
        return
    if self._plugins_operation_running:
        self.set_status("Finish the plugin operation before running analysis.", "warning")
        return
    if not self._targets_action_allowed("analysis"):
        return
    # Analyze runs the saved project file, so a failed save would make it run
    # an older configuration than the one on screen. Refuse instead of
    # silently analyzing stale settings.
    if self._dirty or self._migration_required:
        self.set_status("Save the configuration before running analysis.", "warning")
        return
    selected_keys = self._selected_analyzer_keys()
    # A selection change alters which stored durations are comparable, so the
    # prior model is refreshed before the first progress event can use it.
    self._refresh_analysis_duration_model()
    if not selected_keys:
        available = tuple(item.entry_id for item in self._available_analyzer_items())
        self._write_output(no_analyzer_selection_message(available))
        self.set_status("Select at least one analyzer to run.", "warning")
        return
    # Snapshot the inputs so a project swap during the run cannot attribute
    # the result to a different project than the one that was analyzed.
    cfg = deepcopy(self._cfg)
    project_path = "" if self._project_path is None else str(self._project_path)

    def _run_analysis(
        cancellation: AnalysisCancellation | None = None,
        keys: tuple[str, ...] = selected_keys,
        snapshot_cfg: ConfigDict = cfg,
        snapshot_project_path: str = project_path,
    ) -> None:
        self._execute_analyzers(keys, cfg=snapshot_cfg, project_path=snapshot_project_path, cancellation=cancellation)

    self._start_action(
        "Run selected analyzers",
        _run_analysis,
        action_id="action-analyze",
        cancellable=True,
    )


def _execute_analyzers(
    self: _AnalyzeHost,
    selected_keys: tuple[str, ...],
    *,
    cfg: ConfigDict | None = None,
    project_path: str | None = None,
    cancellation: AnalysisCancellation | None = None,
) -> None:
    if cfg is None:
        cfg = self._cfg
    if project_path is None:
        project_path = "" if self._project_path is None else str(self._project_path)
    handlers = self._analysis_handlers
    runner: Callable[..., object] | None = handlers.get("run_checks_result")
    if runner is None or not callable(runner):
        runner = handlers.get("_run_checks")
    if runner is None or not callable(runner):
        self._emit_output_from_thread("The analyzer runner is unavailable in the current Textual session.")
        return
    # ``callable`` narrows a declared callable to an untyped one, which would
    # turn the run result into an unknown; the annotation keeps the return type.
    analyze_runner: Callable[..., object] = runner
    if not self._configured_target_names():
        self._emit_output_from_thread("No configured analysis targets are available.")
        return
    handler_kwargs: dict[str, object] = {}
    handler_parameters = inspect.signature(analyze_runner).parameters
    if "project_path" in handler_parameters:
        handler_kwargs["project_path"] = project_path
    if "emit_output" in handler_parameters:
        # Stream each reported line as the runner produces it instead of
        # replaying a buffered transcript after the run.
        handler_kwargs["emit_output"] = self._emit_output_from_thread
    if "progress" in handler_parameters:
        # Progress arrives on the worker thread; marshal it to the UI thread
        # before it touches the status bar state.
        handler_kwargs["progress"] = self._receive_analysis_progress
    if "report_detail" in handler_parameters:
        # The in-process fallback should keep the same concise run log as the
        # subprocess path.
        handler_kwargs["report_detail"] = "summary"
    if cancellation is not None and "cancellation" in handler_parameters:
        handler_kwargs["cancellation"] = cancellation
    result = analyze_runner(cfg, list(selected_keys), **handler_kwargs)
    failures = tuple(getattr(result, "failures", _NO_RUN_ITEMS)) if result is not None else ()
    analyzer_failures = tuple(getattr(result, "analyzer_failures", _NO_RUN_ITEMS)) if result is not None else ()
    cancelled = bool(getattr(result, "cancelled", False)) if result is not None else False
    if cancelled:
        self._emit_output_from_thread("Analysis cancelled.")
    elif failures or analyzer_failures:
        problems: list[str] = []
        if failures:
            names = ", ".join(str(getattr(failure, "target_name", "")) for failure in failures)
            total = getattr(result, "total_failed_targets", len(failures))
            problems.append(f"{total} target(s) could not be loaded ({names})")
        if analyzer_failures:
            names = ", ".join(str(getattr(failure, "analyzer_name", "")) for failure in analyzer_failures)
            problems.append(f"{len(analyzer_failures)} analyzer(s) failed ({names})")
        self._emit_output_from_thread(
            f"Analysis finished with problems: {'; '.join(problems)}. Review the output above."
        )
    else:
        self._emit_output_from_thread("Selected analyzers completed.")
    if result is not None and not cancelled:
        self._call_on_ui(self._finish_analysis_run, result)


def _finish_analysis_run(self: _AnalyzeHost, result: object) -> None:
    run_id = _stringify_value(getattr(result, "run_id", "")).strip()
    if not run_id:
        # Even an unpersisted run may have pruned old history, so the cached
        # listing must not keep showing records that no longer exist.
        self._invalidate_results_run_cache()
        self._write_output("This run was not saved to run history, so the Results view still shows earlier runs.")
        self.set_status(
            "This run was not saved to run history. The Results view still shows earlier runs.",
            "warning",
        )
        return
    self._write_output("View findings in Results.")
    self.set_status("Analysis finished. View findings in Results.", "success")
    self._invalidate_results_run_cache()
    self._refresh_analysis_duration_model()
    self._activate_view("results")
    self._request_results_run_selection(run_id)


def _clear_selected_analyzers(self: _AnalyzeHost) -> None:
    if not self._analyze_selected_entry_ids:
        return
    self._analyze_selected_entry_ids.clear()
    self._refresh_view()
    saved = self._persist_analyzer_selection()
    self._refresh_shell_state()
    self._show_analyzer_detail_placeholder()
    if saved:
        self.set_status("Cleared the analyzer selection.", "info")


def _persist_analyzer_selection(self: _AnalyzeHost) -> bool:
    """Write the current analyzer selection to the open configuration.

    A routine auto-save stays quiet: it never opens a modal, and on success it
    preserves the previous unsaved flag so an analyzer change cannot clear an
    unrelated failed setup save. Returns whether the selection reached disk.
    """
    project = self._project
    if project is None:
        return False
    if self._migration_required:
        self._dirty = True
        self.set_status(
            "Configuration uses an older file version. Migrate it before saving the analyzer selection.",
            "warning",
        )
        return False
    data = getattr(project, "data", None)
    if not isinstance(data, dict):
        return False
    ordered_keys = self._selected_analyzer_keys()
    typed_data = cast(dict[str, object], data)
    typed_data["analyzers"] = list(ordered_keys)
    previous_dirty = self._dirty
    was_failed = self._analyzer_save_failed
    if self._persist_project(report_errors=False):
        self._analyzer_save_failed = False
        # A retry that succeeds clears only the analyzer-save contribution to
        # the dirty flag; an unrelated failed setup save stays marked.
        self._dirty = previous_dirty and not was_failed
        self.set_status("Analyzer selection saved.", "success")
        return True
    self._analyzer_save_failed = True
    self._dirty = True
    self.set_status(
        "Could not save the analyzer selection. The change stays in memory; "
        "correct the configuration and change the selection again to retry.",
        "warning",
    )
    return False


def _select_all_analyzers(self: _AnalyzeHost) -> None:
    entry_ids = self._analyzer_entry_ids()
    if not entry_ids:
        self.set_status("No analyzers are available to select.", "warning")
        return
    self._analyze_selected_entry_ids.update(entry_ids)
    self._refresh_view()
    saved = self._persist_analyzer_selection()
    self._refresh_shell_state()
    if not saved:
        return
    count = len(entry_ids)
    label = "analyzer" if count == 1 else "analyzers"
    self.set_status(f"Selected all {count} {label}.", "info")


def _run_generate_change_review(self: _AnalyzeHost) -> None:
    if not self._targets_action_allowed("analysis"):
        return
    # Change Review uses the in-memory configuration while Analyze uses the
    # saved one. Require a saved configuration so both workflows agree.
    if self._dirty or self._migration_required:
        self.set_status("Save the configuration before generating a Change Review.", "warning")
        return
    if not self._setup_has_targets():
        self.set_status("No configured analysis targets are available for Change Review.", "warning")
        return
    start_dir = self._last_review_output_dir
    if start_dir is None:
        start_dir = review_output_dir_location(self._cfg)

    def _on_output_dir(result: Path | str | None) -> None:
        if not isinstance(result, Path):
            self.set_status("Change Review canceled. No artifacts were written.", "info")
            return
        self._last_review_output_dir = result
        cfg = deepcopy(self._cfg)
        targets = list(self._configured_target_names())

        def _run_review(
            snapshot_cfg: ConfigDict = cfg,
            snapshot_targets: list[str] = targets,
            output_dir: Path = result,
        ) -> None:
            self._execute_generate_change_review(snapshot_cfg, snapshot_targets, output_dir=output_dir)

        self._start_action(
            "Generate Change Review",
            _run_review,
            action_id="action-change-review",
        )

    self.push_screen(_FileBrowserScreen(start_paths=[start_dir], directory_only=True), _on_output_dir)


def _execute_generate_change_review(
    self: _AnalyzeHost,
    cfg: ConfigDict | None = None,
    targets: Sequence[str] | None = None,
    *,
    output_dir: Path | None = None,
) -> None:
    if cfg is None:
        cfg = self._cfg
    if targets is None:
        targets = list(self._configured_target_names())
    self._emit_output_from_thread("Generating Change Review for the open configuration...")
    # Prefer the structured handler so the view can show the folder and every
    # generated artifact. The string wrapper stays as a compatibility fallback.
    handler = self._analysis_handlers.get("run_change_review")
    structured = callable(handler)
    if not structured:
        handler = self._analysis_handlers.get("generate_change_review")
    if not callable(handler):
        message = "The Change Review generator is unavailable in the current Textual session."
        self._emit_output_from_thread(message)
        self._call_on_ui(self.set_status, message, "error")
        return
    try:
        result = handler(cfg, targets, output_dir=output_dir)
    except Exception as exc:  # noqa: BLE001
        message = f"Change Review failed: {exc}"
        self._emit_output_from_thread(message)
        self._call_on_ui(self.set_status, message, "error")
        return
    if structured:
        from ..application.change_review import (  # noqa: PLC0415 - keep the review engine off the UI import path
            ChangeReviewOutcome,
            format_change_review_summary,
        )

        if isinstance(result, ChangeReviewOutcome):
            self._emit_output_from_thread(format_change_review_summary(result))
            self._call_on_ui(self._apply_change_review_outcome, result)
            return
    self._emit_output_from_thread(str(result))


def _apply_change_review_outcome(self: _AnalyzeHost, outcome: ChangeReviewOutcome) -> None:
    """Store the structured review result and refresh the view on the UI thread."""
    self._last_review_outcome = outcome
    self._last_review_output_dir = outcome.output_dir
    self._refresh_view()
    self._refresh_shell_state()
    if outcome.failures:
        level = "error" if not outcome.generated else "warning"
        label = "target" if outcome.failed_targets == 1 else "targets"
        self.set_status(f"Change Review finished with {outcome.failed_targets} failed {label}.", level)
        return
    label = "target" if outcome.generated_targets == 1 else "targets"
    self.set_status(f"Change Review generated {outcome.generated_targets} {label}.", "success")


def _refresh_change_review_label(self: _AnalyzeHost) -> None:
    """Render the last review outcome, or the default folder before any run."""
    try:
        label_widget = _query_required(self, "#output-last-review", _CompatStatic)
    except (NoMatches, WrongType):
        return
    outcome = self._last_review_outcome
    if outcome is None:
        default_dir = review_output_dir_location(self._cfg)
        label_widget.update(
            sanitize_terminal_text(f"No Change Review generated in this session. Default output folder: {default_dir}")
        )
        return
    lines = [f"Last output folder: {outcome.output_dir}"]
    for generated in outcome.generated:
        try:
            html_path = generated.html_path.expanduser().resolve()
        except OSError:
            html_path = generated.html_path
        lines.append(f"  {generated.target}: {html_path}")
    for failure in outcome.failures:
        lines.append(f"  {failure.target}: {failure.message}")
    label_widget.update(sanitize_terminal_text("\n".join(lines), keep_newlines=True))


class _TextualAnalyzeMixin:
    """Provides direct analyzer selection and execution behavior."""

    on_selection_list_selection_toggled = on_selection_list_selection_toggled
    on_selection_list_selection_highlighted = on_selection_list_selection_highlighted
    _focus_startup_control = _focus_startup_control
    _available_analyzer_items = _available_analyzer_items
    _analyzer_items = _analyzer_items
    _analyzer_section_groups = _analyzer_section_groups
    _analyzer_entry_ids = _analyzer_entry_ids
    _ordered_analyzer_entry_ids = _ordered_analyzer_entry_ids
    _analyzer_entry = _analyzer_entry
    _normalize_analyze_state = _normalize_analyze_state
    _seed_analyze_selection = _seed_analyze_selection
    _ordered_selected_analyze_entry_ids = _ordered_selected_analyze_entry_ids
    _selected_analyzer_keys = _selected_analyzer_keys
    _analyze_section_list_id = _analyze_section_list_id
    _analyze_section_id_from_list = _analyze_section_id_from_list
    _selection_list_highlighted_entry_id = _selection_list_highlighted_entry_id
    _sync_analyze_selection_from_selection_list = _sync_analyze_selection_from_selection_list
    _update_analyze_selection_list = _update_analyze_selection_list
    _refresh_analyze_target_warning = _refresh_analyze_target_warning
    _refresh_analyze_list = _refresh_analyze_list
    _analyzer_entry_description = _analyzer_entry_description
    _analyzer_detail_renderable = _analyzer_detail_renderable
    _refresh_analyzer_detail = _refresh_analyzer_detail
    _show_analyzer_detail_placeholder = _show_analyzer_detail_placeholder
    _run_selected_analyzers = _run_selected_analyzers
    _execute_analyzers = _execute_analyzers
    _finish_analysis_run = _finish_analysis_run
    _clear_selected_analyzers = _clear_selected_analyzers
    _persist_analyzer_selection = _persist_analyzer_selection
    _select_all_analyzers = _select_all_analyzers
    _run_generate_change_review = _run_generate_change_review
    _execute_generate_change_review = _execute_generate_change_review
    _apply_change_review_outcome = _apply_change_review_outcome
    _refresh_change_review_label = _refresh_change_review_label


__all__ = ["_TextualAnalyzeMixin"]
