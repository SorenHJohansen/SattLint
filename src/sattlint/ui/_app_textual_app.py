# pyright: reportPrivateUsage=false, reportIncompatibleMethodOverride=false
# The shell assembles the UI's private mixins and shared Textual aliases by design,
# and its synchronous quit/back actions intentionally override Textual's async ones.

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from ..analyzers.framework import AnalyzerSpec
from ..cli.interaction import MenuInteraction
from ..config.types import ConfigDict
from ..project import SattLintProjectFile
from ..runs import RunSummary
from ._app_textual_actions import (
    _FocusTarget,
    _InteractionPane,
    _PendingInteraction,
    _ResponseCallback,
    _TextualActionsMixin,
)
from ._app_textual_analyze import _TextualAnalyzeMixin
from ._app_textual_progress import _AnalysisProgressState, _TextualProgressMixin
from ._app_textual_results import _TextualResultsMixin
from ._app_textual_settings import _TextualSettingsMixin
from ._app_textual_setup import _TextualSetupMixin
from ._app_textual_shared import (
    _TEXTUAL_APP,
    _TEXTUAL_BUTTON,
    _TEXTUAL_COMPOSE_RESULT,
    _TEXTUAL_FOOTER,
    _TEXTUAL_HORIZONTAL,
    _TEXTUAL_LIST_VIEW,
    _TEXTUAL_STATIC,
    _TEXTUAL_VERTICAL,
    APP_SHELL_BINDINGS,
    DEFAULT_SHELL_TITLE,
    MENU_DEFINITIONS,
    TEXTUAL_SHELL_CSS,
    InteractionRequest,
    TextualInteractionBridge,
    _SessionOutputLog,
    _ShellViewState,
)
from ._app_textual_widgets import _MenubarWidget

if TYPE_CHECKING:
    from textual.app import App as _AppBase
    from textual.app import ComposeResult as _ComposeResult
    from textual.binding import BindingType
    from textual.widgets import RichLog as _SessionOutputWidget
else:
    _AppBase = _TEXTUAL_APP
    _ComposeResult = _TEXTUAL_COMPOSE_RESULT
    _SessionOutputWidget = _SessionOutputLog

_DEFAULT_VIEW_REGISTRY: dict[str, _ShellViewState] = {
    "analyze": _ShellViewState(
        action_id="action-analyze",
        title="Analyze",
        description="",
        note="",
    ),
    "settings": _ShellViewState(
        action_id="action-settings",
        title="App Settings",
        description="App-level settings shared across every configuration.",
        note="App settings are saved to your user config (config.toml).",
    ),
    "results": _ShellViewState(
        action_id="action-results",
        title="Results",
        description="Browse previous analysis runs and inspect their results.",
        note="Select a run on the left, then browse the results tree.",
    ),
    "setup": _ShellViewState(
        action_id="action-setup",
        title="Configuration Settings",
        description="Click targets to add or remove them, then adjust directories and runtime settings inline.",
        note="Changes are saved automatically to the configuration file.",
    ),
    "output": _ShellViewState(
        action_id="action-output",
        title="Change Review",
        description="Generate Change Review artifacts for the configured project.",
        note="Open the JSON and Markdown artifacts from the review output directory.",
    ),
}


if TYPE_CHECKING or _TEXTUAL_APP is not None:

    class SattLintTextualAppImpl(
        _TextualSetupMixin,
        _TextualActionsMixin,
        _TextualAnalyzeMixin,
        _TextualProgressMixin,
        _TextualSettingsMixin,
        _TextualResultsMixin,
        _AppBase[object],
    ):
        """Owns the main Textual shell by composing the setup, actions, analyze, settings, and results mixins."""

        TITLE = DEFAULT_SHELL_TITLE

        BINDINGS: ClassVar[list[BindingType]] = [*APP_SHELL_BINDINGS]

        _VIEW_REGISTRY: ClassVar[dict[str, _ShellViewState]] = _DEFAULT_VIEW_REGISTRY
        _VIEW_ACTIONS: ClassVar[dict[str, str]] = {
            state.action_id: view_name for view_name, state in _DEFAULT_VIEW_REGISTRY.items()
        }

        CSS = TEXTUAL_SHELL_CSS

        @property
        def _dirty(self) -> bool:
            """Whether the project or the app settings have unsaved changes."""
            return self._project_dirty or self._app_settings_unsaved

        @_dirty.setter
        def _dirty(self, value: bool) -> None:
            # A direct write describes the project configuration. A successful
            # app-settings save clears its own flag in the settings view.
            self._project_dirty = bool(value)

        def __init__(  # noqa: PLR0915 - the shell owns a lot of small pieces of session state
            self,
            *,
            cfg: ConfigDict,
            summarize_targets_fn: Callable[[ConfigDict], object],
            get_help_text_fn: Callable[[ConfigDict], object] | None = None,
            save_config_fn: Callable[[Path, ConfigDict], None],
            config_path: Path | None,
            quit_app_error: type[BaseException],
            analysis_handlers: dict[str, Callable[..., object]] | None = None,
            get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]] | None = None,
            ensure_ast_cache_fn: Callable[..., bool] | None = None,
        ) -> None:
            super().__init__()
            self._analysis_handlers = analysis_handlers or {}
            self._get_enabled_analyzers_fn = get_enabled_analyzers_fn
            self._ensure_ast_cache_fn = ensure_ast_cache_fn
            self._cfg = cfg
            self._app_only_cfg = dict(cfg)
            self._summarize_targets_fn = summarize_targets_fn
            self._get_help_text_fn = get_help_text_fn
            self._save_config_fn = save_config_fn
            # ``_config_path`` always names the user config file. The open
            # project file lives in ``_project_path`` so a run started before
            # any project is opened is not attributed to the user config.
            self._config_path = config_path
            self._project_path: Path | None = None
            self._quit_app_error = quit_app_error
            self._busy = False
            # Project changes are saved to the project file; app settings are
            # saved to the user config. Keeping them apart stops a successful
            # app save from claiming an unsaved project is saved.
            self._project_dirty = False
            self._app_settings_unsaved = False
            self._quitting = False
            self._active_cancellation = None
            self._cancel_requested = False
            self._active_view = "analyze"
            self._active_job_action_id: str | None = None
            self._active_job_label: str | None = None
            self._active_job_started_at: float | None = None
            self._project: SattLintProjectFile | None = None
            self._ast_refresh_pending = False
            self._analyze_focused_entry_id: str | None = None
            self._analyze_selected_entry_ids: set[str] = set()
            self._analyze_help_shown = False
            self._suppress_analyze_events = False
            self._selected_run_record = None
            self._results_run_summaries: list[RunSummary] = []
            self._results_empty_state_written = False
            self._results_tree_widget = None
            self._results_pending_run_id: str | None = None
            self._results_findings_widget = None
            self._selected_results_module = None
            self._results_show_empty_analyzers_flag = False
            self._results_acknowledged: frozenset[str] = frozenset()
            self._results_navigation: object | None = None
            self._results_tree_render_key: str | None = None
            self._results_tree_run_id: str | None = None
            self._setup_candidate_index = 0
            self._setup_target_names_list: list[str] = []
            self._selected_configured_target: str | None = None
            self._active_request: InteractionRequest | None = None
            self._active_request_callback: _ResponseCallback | None = None
            self._interaction_pane: _InteractionPane | None = None
            self._interaction_previous_focus: _FocusTarget | None = None
            self._error_modal_active = False
            self._pending_interactions: deque[_PendingInteraction] = deque()
            self._pending_ui_tasks: set[asyncio.Task[object]] = set()
            self._last_output_line: str | None = None
            self._session_output_lines: list[str] = []
            self._session_output_dropped_line_count = 0
            self._pending_error_target_name: str | None = None
            self._last_output_target_name: str | None = None
            self._analysis_progress: _AnalysisProgressState | None = None

        def compose(self) -> _ComposeResult:  # noqa: PLR0915
            with _TEXTUAL_VERTICAL(id="top-bar"):
                yield _MenubarWidget(menus=MENU_DEFINITIONS)
                with _TEXTUAL_HORIZONTAL(id="nav-tabs"):
                    yield _TEXTUAL_STATIC("Analyze", id="nav-tab-analyze", classes="nav-tab")
                    yield _TEXTUAL_STATIC("Results", id="nav-tab-results", classes="nav-tab")
                    yield _TEXTUAL_STATIC("Configuration Settings", id="nav-tab-setup", classes="nav-tab")
                    yield _TEXTUAL_STATIC("App Settings", id="nav-tab-settings", classes="nav-tab")
                    yield _TEXTUAL_STATIC("Change Review", id="nav-tab-output", classes="nav-tab")
            with _TEXTUAL_VERTICAL(id="content-host"):
                with _TEXTUAL_VERTICAL(id="workspace-host"):  # noqa: SIM117
                    with _TEXTUAL_VERTICAL(id="view-pane"):
                        yield _TEXTUAL_STATIC("", id="view-title")
                        with _TEXTUAL_VERTICAL(id="view-host"):
                            with _TEXTUAL_HORIZONTAL(id="view-header"):
                                with _TEXTUAL_VERTICAL(id="view-side-actions"):  # noqa: SIM117
                                    with _TEXTUAL_HORIZONTAL(id="analyze-actions-primary", classes="is-hidden"):
                                        with _TEXTUAL_HORIZONTAL(id="analyze-run-zone"):
                                            yield _TEXTUAL_BUTTON(
                                                "Run selected analyses",
                                                id="analyze-run-selected",
                                                classes="raised-button toolbar-button",
                                            )
                                            yield _TEXTUAL_BUTTON(
                                                "Cancel run",
                                                id="analyze-cancel-run",
                                                classes="raised-button toolbar-button",
                                                disabled=True,
                                            )
                                        with _TEXTUAL_HORIZONTAL(id="analyze-selection-zone"):
                                            yield _TEXTUAL_BUTTON(
                                                "Clear output",
                                                id="analyze-clear-output",
                                                classes="raised-button toolbar-button",
                                            )
                                with _TEXTUAL_VERTICAL(id="view-copy"):
                                    yield _TEXTUAL_STATIC("", id="view-description")
                                    yield _TEXTUAL_STATIC("", id="view-note")
                            with _TEXTUAL_HORIZONTAL(id="analyze-split-body"):
                                with _TEXTUAL_VERTICAL(id="analyze-browser", classes="is-hidden"):  # noqa: SIM117
                                    with _TEXTUAL_VERTICAL(id="analyze-browser-left"):
                                        with _TEXTUAL_HORIZONTAL(id="analyze-list-actions", classes="is-hidden"):
                                            yield _TEXTUAL_BUTTON(
                                                "Select all",
                                                id="analyze-select-all",
                                                classes="raised-button",
                                            )
                                            yield _TEXTUAL_BUTTON(
                                                "Clear selection",
                                                id="analyze-clear-selection",
                                                classes="raised-button",
                                            )
                                        with _TEXTUAL_VERTICAL(id="analyze-list-host"):
                                            pass
                                with _TEXTUAL_VERTICAL(id="output-pane"):
                                    yield _TEXTUAL_STATIC("Session output", id="output-title")
                                    yield _SessionOutputWidget(id="output")
                        with _TEXTUAL_HORIZONTAL(id="setup-browser", classes="is-hidden"):
                            with _TEXTUAL_VERTICAL(id="setup-targets-section"):
                                with _TEXTUAL_HORIZONTAL(id="setup-targets-actions"):
                                    yield _TEXTUAL_BUTTON("Add", id="setup-target-browse", classes="raised-button")
                                    yield _TEXTUAL_BUTTON(
                                        "Remove", id="setup-target-remove", classes="raised-button", disabled=True
                                    )
                                with _TEXTUAL_VERTICAL(id="setup-targets-col"):
                                    yield _TEXTUAL_STATIC("Analysis Targets", id="setup-targets-title")
                                    with _TEXTUAL_VERTICAL(id="setup-target-inner"):
                                        yield _TEXTUAL_LIST_VIEW(id="setup-target-listview")
                            with _TEXTUAL_VERTICAL(id="setup-settings-section"):  # noqa: SIM117
                                with _TEXTUAL_VERTICAL(id="setup-settings-col"):
                                    with _TEXTUAL_VERTICAL(id="setup-group-program", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("Program Folder", classes="settings-card-title")
                                        with _TEXTUAL_HORIZONTAL(classes="setup-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Change folder",
                                                id="setup-edit-program-dir",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_STATIC(
                                                "", id="setup-label-program-dir", classes="setup-row-label"
                                            )
                                    with _TEXTUAL_VERTICAL(id="setup-group-abb", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("ABB Library", classes="settings-card-title")
                                        with _TEXTUAL_HORIZONTAL(classes="setup-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Change folder",
                                                id="setup-edit-abb-dir",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_STATIC(
                                                "", id="setup-label-abb-dir", classes="setup-row-label"
                                            )
                                    with _TEXTUAL_VERTICAL(id="setup-group-other", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("Other Libraries", classes="settings-card-title")
                                        with _TEXTUAL_HORIZONTAL(classes="setup-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Add",
                                                id="setup-edit-other-lib-dirs",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_BUTTON(
                                                "Remove",
                                                id="setup-edit-other-lib-dirs-remove",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_STATIC(
                                                "", id="setup-label-other-dirs", classes="setup-row-label"
                                            )
                                    with _TEXTUAL_VERTICAL(id="setup-group-icf", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("ICF Folder", classes="settings-card-title")
                                        with _TEXTUAL_HORIZONTAL(classes="setup-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Change folder",
                                                id="setup-edit-icf-dir",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_STATIC(
                                                "", id="setup-label-icf-dir", classes="setup-row-label"
                                            )
                                    with _TEXTUAL_VERTICAL(id="setup-group-mode", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("Mode & Config", classes="settings-card-title")
                                        with _TEXTUAL_HORIZONTAL(classes="setup-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Switch mode",
                                                id="setup-toggle-mode",
                                                classes="raised-button setup-row-button",
                                            )
                                            yield _TEXTUAL_STATIC("", id="setup-label-mode", classes="setup-row-label")
                        with _TEXTUAL_HORIZONTAL(id="settings-browser", classes="is-hidden"):  # noqa: SIM117
                            with _TEXTUAL_VERTICAL(id="settings-settings-section"):
                                with _TEXTUAL_VERTICAL(id="settings-settings-col"):
                                    with _TEXTUAL_HORIZONTAL(id="settings-cards-row"):
                                        with _TEXTUAL_VERTICAL(
                                            id="settings-group-run-history", classes="settings-group-box"
                                        ):
                                            yield _TEXTUAL_STATIC("Run History", classes="settings-card-title")
                                            with _TEXTUAL_VERTICAL(classes="settings-row"):
                                                yield _TEXTUAL_BUTTON(
                                                    "Run history",
                                                    id="settings-toggle-run-history",
                                                    classes="raised-button settings-row-button",
                                                )
                                                yield _TEXTUAL_STATIC(
                                                    "", id="settings-label-run-history", classes="setup-row-label"
                                                )
                                            with _TEXTUAL_VERTICAL(classes="settings-row"):
                                                yield _TEXTUAL_BUTTON(
                                                    "Run history limit",
                                                    id="settings-edit-run-history-limit",
                                                    classes="raised-button settings-row-button",
                                                )
                                                yield _TEXTUAL_STATIC(
                                                    "",
                                                    id="settings-label-run-history-limit",
                                                    classes="setup-row-label",
                                                )
                                        with _TEXTUAL_VERTICAL(
                                            id="settings-group-output", classes="settings-group-box"
                                        ):
                                            yield _TEXTUAL_STATIC("Output & Logging", classes="settings-card-title")
                                            with _TEXTUAL_VERTICAL(classes="settings-row"):
                                                yield _TEXTUAL_BUTTON(
                                                    "Debug logging",
                                                    id="settings-toggle-debug",
                                                    classes="raised-button settings-row-button",
                                                )
                                                yield _TEXTUAL_STATIC(
                                                    "", id="settings-label-debug", classes="setup-row-label"
                                                )
                                            with _TEXTUAL_VERTICAL(classes="settings-row"):
                                                yield _TEXTUAL_BUTTON(
                                                    "Session output retention",
                                                    id="settings-edit-output-retention",
                                                    classes="raised-button settings-row-button",
                                                )
                                                yield _TEXTUAL_STATIC(
                                                    "",
                                                    id="settings-label-output-retention",
                                                    classes="setup-row-label",
                                                )
                                    with _TEXTUAL_VERTICAL(id="settings-group-review", classes="settings-group-box"):
                                        yield _TEXTUAL_STATIC("Change Review", classes="settings-card-title")
                                        with _TEXTUAL_VERTICAL(classes="settings-row"):
                                            yield _TEXTUAL_BUTTON(
                                                "Review output folder",
                                                id="settings-edit-review-output-dir",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _TEXTUAL_STATIC(
                                                "", id="settings-label-review-output-dir", classes="setup-row-label"
                                            )
                        with _TEXTUAL_HORIZONTAL(id="results-browser", classes="is-hidden"):
                            with _TEXTUAL_VERTICAL(id="results-runs-section"):
                                with _TEXTUAL_HORIZONTAL(id="results-runs-actions"):
                                    yield _TEXTUAL_BUTTON(
                                        "Delete run",
                                        id="results-delete-run",
                                        classes="raised-button results-header-button",
                                        disabled=True,
                                    )
                                with _TEXTUAL_VERTICAL(id="results-runs-col"):
                                    yield _TEXTUAL_STATIC("Previous Runs", id="results-runs-title")
                                    yield _TEXTUAL_LIST_VIEW(id="results-runs-list")
                            with _TEXTUAL_VERTICAL(id="results-detail-section"):
                                with _TEXTUAL_HORIZONTAL(id="results-tabs"):
                                    yield _TEXTUAL_BUTTON(
                                        "Expand all",
                                        id="results-expand-all",
                                        classes="raised-button results-header-button",
                                    )
                                    yield _TEXTUAL_BUTTON(
                                        "Collapse all",
                                        id="results-collapse-all",
                                        classes="raised-button results-header-button",
                                    )
                                with _TEXTUAL_HORIZONTAL(id="results-module-browser"):
                                    with _TEXTUAL_VERTICAL(id="results-tree-host"):
                                        yield _TEXTUAL_STATIC("Modules", classes="results-pane-title")
                                    with _TEXTUAL_VERTICAL(id="results-findings-host"):
                                        yield _TEXTUAL_STATIC("Findings", classes="results-pane-title")
                        with _TEXTUAL_HORIZONTAL(id="output-browser", classes="is-hidden"):  # noqa: SIM117
                            with _TEXTUAL_VERTICAL(id="output-section"):
                                with _TEXTUAL_VERTICAL(id="output-group", classes="settings-group-box"):
                                    yield _TEXTUAL_STATIC("Change Review", classes="settings-card-title")
                                    yield _TEXTUAL_STATIC(
                                        "Generate a Change Review for the configured project. The review "
                                        "summarizes what changed across the analyzed targets and is written "
                                        "as JSON and Markdown into the configured review output folder.",
                                        id="output-description",
                                    )
                                    with _TEXTUAL_VERTICAL(classes="settings-row"):
                                        yield _TEXTUAL_BUTTON(
                                            "Generate Change Review",
                                            id="output-generate-change-review",
                                            classes="raised-button settings-row-button",
                                        )
                with _TEXTUAL_VERTICAL(id="interaction-host"):
                    pass
            with _TEXTUAL_HORIZONTAL(id="status-bar"):
                yield _TEXTUAL_STATIC("", id="status-project")
                yield _TEXTUAL_STATIC("", id="status-progress")
                yield _TEXTUAL_STATIC("", id="status-summary", classes="summary-strip")
            yield _TEXTUAL_FOOTER()

        def on_mount(self) -> None:
            self._refresh_summary()
            self._refresh_view()
            self._refresh_shell_state()
            self._clear_session_output()
            self._write_output(
                "Welcome to SattLint.\n\n"
                "No configuration is open yet. Use Open Configuration or New Configuration in the top bar "
                "to load or create a configuration, then configure its setup and run analyses."
            )
            self._analyze_help_shown = True
            self._focus_startup_control()

        def _view_state(self, view_name: str) -> _ShellViewState:
            return self._VIEW_REGISTRY.get(view_name, self._VIEW_REGISTRY["analyze"])

    SattLintTextualAppImpl.__name__ = "SattLintTextualApp"
    SattLintTextualAppImpl.__qualname__ = "SattLintTextualApp"
    SattLintTextualApp = SattLintTextualAppImpl
else:  # pragma: no cover - optional dependency path
    SattLintTextualApp = None


def run_textual_shell(
    cfg: ConfigDict,
    *,
    summarize_targets_fn: Callable[[ConfigDict], object],
    get_help_text_fn: Callable[[ConfigDict], object] | None = None,
    save_config_fn: Callable[[Path, ConfigDict], None],
    config_path: Path | None,
    quit_app_error: type[BaseException],
    analysis_handlers: dict[str, Callable[..., object]] | None = None,
    get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]] | None = None,
    has_analyzed_targets_fn: Callable[[ConfigDict], bool] | None = None,
    ensure_ast_cache_fn: Callable[..., bool] | None = None,
    set_textual_menu_interaction_fn: Callable[[MenuInteraction | None], None] | None = None,
    clear_textual_menu_interaction_fn: Callable[[], None] | None = None,
) -> None:
    if _TEXTUAL_APP is None:
        raise RuntimeError("Textual UI requested, but textual is not installed")

    textual_app = SattLintTextualApp(
        cfg=cfg,
        summarize_targets_fn=summarize_targets_fn,
        analysis_handlers=analysis_handlers,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        ensure_ast_cache_fn=ensure_ast_cache_fn,
        get_help_text_fn=get_help_text_fn,
        save_config_fn=save_config_fn,
        config_path=config_path,
        quit_app_error=quit_app_error,
    )
    bridge = TextualInteractionBridge(
        submit_request_fn=lambda request: textual_app.call_from_thread(textual_app.present_request, request)
    )
    if set_textual_menu_interaction_fn is not None:
        set_textual_menu_interaction_fn(bridge.as_menu_interaction())
    try:
        textual_app.run()
    finally:
        if clear_textual_menu_interaction_fn is not None:
            clear_textual_menu_interaction_fn()
