# pyright: reportPrivateUsage=false, reportIncompatibleMethodOverride=false
# The shell assembles the UI's private mixins and shared widget classes by
# design, and its synchronous quit/back actions intentionally override Textual's
# async ones.

from __future__ import annotations

import asyncio
import contextlib
import os
import select
import sys
import threading
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches, WrongType
from textual.events import Resize
from textual.widgets import Button, Footer, ListView

from ..analyzers.framework import AnalyzerSpec
from ..application.interaction import MenuInteraction
from ..application.prewarm_session import PrewarmCoordinator
from ..application.update_check import UpdateStatus, check_for_update, update_checks_disabled
from ..config.types import ConfigDict
from ..project import SattLintProjectFile
from ..project.targets import ProjectTargetCandidate
from ..runs import RunRecord, RunSummary
from ._app_textual_actions import (
    _FocusTarget,
    _InteractionPane,
    _PendingInteraction,
    _ResponseCallback,
    _TextualActionsMixin,
)
from ._app_textual_analyze import _TextualAnalyzeMixin
from ._app_textual_plugins import _TextualPluginsMixin
from ._app_textual_progress import _AnalysisProgressState, _TextualProgressMixin
from ._app_textual_results import _TextualResultsMixin
from ._app_textual_settings import _TextualSettingsMixin
from ._app_textual_setup import _TextualSetupMixin
from ._app_textual_shared import (
    APP_SHELL_BINDINGS,
    DEFAULT_SHELL_TITLE,
    MENU_DEFINITIONS,
    TEXTUAL_SHELL_CSS,
    InteractionRequest,
    TextualInteractionBridge,
    _CompatStatic,
    _SessionOutputLog,
    _ShellViewState,
)
from ._app_textual_status import _TextualStatusMixin
from ._app_textual_widgets import _MenubarWidget

if TYPE_CHECKING:
    from textual.binding import BindingType

    from ..application.cancellation import AnalysisCancellation
    from ..application.change_review import ChangeReviewOutcome
    from ._app_textual_results import _FindingsReport, _ModuleNavigation, _ModuleSelection, _ResultsTree
    from ._app_textual_setup import _IntervalTimer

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
        description="Generate HTML Change Review reports for the open configuration.",
        note="Choose the output folder for each review before it is written.",
    ),
    "plugins": _ShellViewState(
        action_id="action-plugins",
        title="Plugins",
        description="Manage external analyzer plugins installed in the active Python environment.",
        note="",
    ),
}

#: Below this width the status bar hides the project and summary segments and
#: shortens the live progress text.
_STATUS_COMPACT_WIDTH = 140

#: At and above this width the full progress text fits beside the project and
#: summary segments. Between the two widths the medium text keeps positions
#: and the estimate without the current names.
_STATUS_FULL_WIDTH = 170


class SattLintTextualAppImpl(
    _TextualSetupMixin,
    _TextualActionsMixin,
    _TextualAnalyzeMixin,
    _TextualProgressMixin,
    _TextualStatusMixin,
    _TextualSettingsMixin,
    _TextualResultsMixin,
    _TextualPluginsMixin,
    App[None],
):
    """Owns the main Textual shell by composing the setup, actions, analyze, settings, and results mixins."""

    TITLE = DEFAULT_SHELL_TITLE

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("f1", "show_help", "Help", show=False),
        *APP_SHELL_BINDINGS,
    ]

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
        summarize_targets_fn: Callable[[ConfigDict], str],
        get_help_text_fn: Callable[[ConfigDict], str] | None = None,
        save_config_fn: Callable[[Path, ConfigDict], None],
        config_path: Path | None,
        quit_app_error: type[BaseException],
        analysis_handlers: dict[str, Callable[..., object]] | None = None,
        get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]] | None = None,
        refresh_ast_cache_fn: Callable[..., bool] | None = None,
        probe_report_cache_fn: Callable[..., bool] | None = None,
        prewarm_report_cache_fn: Callable[..., bool] | None = None,
    ) -> None:
        super().__init__()
        self._analysis_handlers = analysis_handlers or {}
        self._get_enabled_analyzers_fn = get_enabled_analyzers_fn
        self._refresh_ast_cache_fn = refresh_ast_cache_fn
        self._probe_report_cache_fn = probe_report_cache_fn
        self._prewarm_report_cache_fn = prewarm_report_cache_fn
        self._prewarm_coordinator = PrewarmCoordinator()
        self._project_generation = self._prewarm_coordinator.generation
        self._action_run_id = 0
        self._cfg = cfg
        self._app_only_cfg: ConfigDict = cfg.copy()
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
        self._active_cancellation: AnalysisCancellation | None = None
        self._cancel_requested = False
        self._active_view = "analyze"
        self._active_job_action_id: str | None = None
        self._active_job_label: str | None = None
        self._active_job_started_at: float | None = None
        self._project: SattLintProjectFile | None = None
        self._migration_required = False
        self._edited_analysis_keys: set[str] = set()
        self._show_advanced = False
        self._show_run_log = True
        self._last_review_output_dir: Path | None = None
        self._last_review_outcome: ChangeReviewOutcome | None = None
        self._status_message = ""
        self._status_message_level = "info"
        self._analyzer_save_failed = False
        self._analyze_focused_entry_id: str | None = None
        self._analyze_selected_entry_ids: set[str] = set()
        self._suppress_analyze_events = False
        self._selected_run_record: RunRecord | None = None
        self._results_run_summaries: list[RunSummary] = []
        self._results_run_summaries_cache: tuple[RunSummary, ...] = ()
        self._results_run_summaries_cache_key: tuple[str, int] | None = None
        self._results_run_summaries_cache_epoch = 0
        self._results_tree_widget: _ResultsTree | None = None
        self._results_pending_run_id: str | None = None
        self._results_findings_widget: _FindingsReport | None = None
        self._selected_results_module: _ModuleSelection | None = None
        self._results_show_empty_analyzers_flag = False
        self._results_acknowledged: frozenset[str] = frozenset()
        self._results_navigation: _ModuleNavigation | None = None
        self._results_tree_render_key: str | None = None
        self._results_tree_run_id: str | None = None
        self._project_load_warnings: tuple[str, ...] = ()
        self._project_scan_warnings: tuple[str, ...] = ()
        self._project_scan_errors: tuple[str, ...] = ()
        self._limit_notices: tuple[str, ...] = ()
        self._unreadable_runs_pruned = False
        self._update_status: UpdateStatus | None = None
        self._setup_candidate_index = 0
        self._setup_candidate_cache: tuple[tuple[object, ...], tuple[ProjectTargetCandidate, ...]] | None = None
        self._setup_target_names_list: list[str] = []
        self._selected_configured_target: str | None = None
        self._active_request: InteractionRequest | None = None
        self._active_request_callback: _ResponseCallback | None = None
        self._interaction_pane: _InteractionPane | None = None
        self._interaction_previous_focus: _FocusTarget | None = None
        self._error_modal_active = False
        self._pending_interactions: deque[_PendingInteraction] | None = deque()
        self._pending_ui_tasks: set[asyncio.Task[None]] | None = set()
        self._last_output_line: str | None = None
        self._session_output_lines: list[str] = []
        self._session_output_dropped_line_count = 0
        self._pending_error_target_name: str | None = None
        self._last_output_target_name: str | None = None
        self._analysis_progress: _AnalysisProgressState | None = None
        self._output_title_spinner_frame_index = 0
        self._output_title_spinner_timer: _IntervalTimer | None = None
        self._output_title_spinner_running = False
        self._startup_output = ""
        self._analyze_help_entry_id: str | None = None
        self._status_progress_rendered: str | None = None
        self._status_compact = True
        self._status_medium = False
        self._plugins_records: tuple[object, ...] = ()
        self._plugins_selected_key: str | None = None
        self._plugins_restart_required = False
        self._plugins_pending_restart_keys: set[str] = set()
        self._plugins_pending_removed: list[object] = []
        self._plugins_operation_running = False
        self._plugins_inventory_loaded = False

    def compose(self) -> ComposeResult:  # noqa: PLR0915
        with Vertical(id="top-bar"):
            yield _MenubarWidget(menus=MENU_DEFINITIONS)
            with Horizontal(id="nav-tabs"):
                yield _CompatStatic("Analyze", id="nav-tab-analyze", classes="nav-tab nav-tab-active")
                yield _CompatStatic("Results", id="nav-tab-results", classes="nav-tab")
                yield _CompatStatic("Configuration Settings", id="nav-tab-setup", classes="nav-tab")
                yield _CompatStatic("App Settings", id="nav-tab-settings", classes="nav-tab")
                yield _CompatStatic("Change Review", id="nav-tab-output", classes="nav-tab")
                yield _CompatStatic("Plugins", id="nav-tab-plugins", classes="nav-tab")
        with Vertical(id="content-host"):
            yield _CompatStatic("", id="plugins-restart-banner", classes="is-hidden")
            with Vertical(id="workspace-host", classes="analyze-split"):  # noqa: SIM117
                with Vertical(id="view-pane"):
                    yield _CompatStatic("", id="view-title")
                    with Vertical(id="view-host"):
                        with Horizontal(id="view-header"):
                            with Vertical(id="view-side-actions"):  # noqa: SIM117
                                with Horizontal(id="analyze-actions-primary"):
                                    with Horizontal(id="analyze-run-zone"):
                                        yield Button(
                                            "Run selected analyses",
                                            id="analyze-run-selected",
                                            classes="raised-button toolbar-button",
                                        )
                                        yield Button(
                                            "Cancel run",
                                            id="analyze-cancel-run",
                                            classes="raised-button toolbar-button",
                                            disabled=True,
                                        )
                                    with Horizontal(id="analyze-selection-zone"):
                                        yield Button(
                                            "Hide log",
                                            id="analyze-toggle-output",
                                            classes="raised-button toolbar-button",
                                        )
                                        yield Button(
                                            "Clear log",
                                            id="analyze-clear-output",
                                            classes="raised-button toolbar-button",
                                        )
                            with Vertical(id="view-copy"):
                                yield _CompatStatic("", id="view-description")
                                yield _CompatStatic("", id="view-note")
                        with Horizontal(id="analyze-split-body"):
                            with Vertical(id="analyze-browser"):  # noqa: SIM117
                                with Vertical(id="analyze-browser-left"):
                                    yield _CompatStatic(
                                        "No analysis targets are configured. Add a target in "
                                        "Configuration Settings to run analyzers.",
                                        id="analyze-targets-warning",
                                        classes="analyze-targets-warning is-hidden",
                                    )
                                    with Horizontal(id="analyze-list-actions", classes="is-hidden"):
                                        yield Button(
                                            "Select all",
                                            id="analyze-select-all",
                                            classes="raised-button",
                                        )
                                        yield Button(
                                            "Clear all",
                                            id="analyze-clear-selection",
                                            classes="raised-button",
                                        )
                                    with Vertical(id="analyze-list-host"):
                                        pass
                            with Vertical(id="analyze-right"):
                                with VerticalScroll(id="analyze-detail-scroll"):
                                    yield _CompatStatic(
                                        "Select an analyzer to see what it reports.",
                                        id="analyze-detail",
                                    )
                                with Vertical(id="output-pane"):
                                    yield _CompatStatic("Run log", id="output-title")
                                    yield _SessionOutputLog(id="output")
                    with Horizontal(id="setup-browser", classes="is-hidden"):
                        with Vertical(id="setup-targets-section"):
                            with Horizontal(id="setup-targets-actions"):
                                yield Button("Add", id="setup-target-browse", classes="raised-button")
                                yield Button("Remove", id="setup-target-remove", classes="raised-button", disabled=True)
                            with Vertical(id="setup-targets-col"):
                                yield _CompatStatic("Analysis Targets", id="setup-targets-title")
                                with Vertical(id="setup-target-inner"):
                                    yield ListView(id="setup-target-listview")
                        with Vertical(id="setup-settings-section"):
                            with Horizontal(id="setup-settings-actions"):
                                yield Button(
                                    "Show advanced",
                                    id="setup-toggle-advanced",
                                    classes="raised-button setup-row-button",
                                )
                                yield Button(
                                    "Refresh AST cache",
                                    id="setup-refresh-ast-cache",
                                    classes="raised-button setup-row-button",
                                )
                            with Vertical(id="setup-settings-col"):
                                with Vertical(id="setup-group-program", classes="settings-group-box"):
                                    yield _CompatStatic("Program Folder", classes="settings-card-title")
                                    with Horizontal(classes="setup-row"):
                                        yield Button(
                                            "Change folder",
                                            id="setup-edit-program-dir",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield _CompatStatic("", id="setup-label-program-dir", classes="setup-row-label")
                                with Vertical(id="setup-group-abb", classes="settings-group-box"):
                                    yield _CompatStatic("ABB Library", classes="settings-card-title")
                                    with Horizontal(classes="setup-row"):
                                        yield Button(
                                            "Change folder",
                                            id="setup-edit-abb-dir",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield _CompatStatic("", id="setup-label-abb-dir", classes="setup-row-label")
                                with Vertical(id="setup-group-other", classes="settings-group-box"):
                                    yield _CompatStatic("Other Libraries", classes="settings-card-title")
                                    with Horizontal(classes="setup-row"):
                                        yield Button(
                                            "Add",
                                            id="setup-edit-other-lib-dirs",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield Button(
                                            "Remove",
                                            id="setup-edit-other-lib-dirs-remove",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield _CompatStatic("", id="setup-label-other-dirs", classes="setup-row-label")
                                with Vertical(id="setup-group-icf", classes="settings-group-box"):
                                    yield _CompatStatic("ICF Folder", classes="settings-card-title")
                                    with Horizontal(classes="setup-row"):
                                        yield Button(
                                            "Change folder",
                                            id="setup-edit-icf-dir",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield _CompatStatic("", id="setup-label-icf-dir", classes="setup-row-label")
                                with Vertical(id="setup-group-mode", classes="settings-group-box"):
                                    yield _CompatStatic("Mode & Config", classes="settings-card-title")
                                    with Horizontal(classes="setup-row"):
                                        yield Button(
                                            "Switch mode",
                                            id="setup-toggle-mode",
                                            classes="raised-button setup-row-button",
                                        )
                                        yield _CompatStatic("", id="setup-label-mode", classes="setup-row-label")
                    with Horizontal(id="settings-browser", classes="is-hidden"):  # noqa: SIM117
                        with Vertical(id="settings-settings-section"):
                            with Horizontal(id="settings-actions-row"):
                                yield Button(
                                    "Show advanced",
                                    id="settings-toggle-advanced",
                                    classes="raised-button settings-row-button",
                                )
                            with Vertical(id="settings-settings-col"):  # noqa: SIM117
                                with Horizontal(id="settings-cards-row"):
                                    with Vertical(id="settings-group-run-history", classes="settings-group-box"):
                                        yield _CompatStatic("Run History", classes="settings-card-title")
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Run history",
                                                id="settings-toggle-run-history",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "", id="settings-label-run-history", classes="setup-row-label"
                                            )
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Run history limit",
                                                id="settings-edit-run-history-limit",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "",
                                                id="settings-label-run-history-limit",
                                                classes="setup-row-label",
                                            )
                                    with Vertical(id="settings-group-output", classes="settings-group-box"):
                                        yield _CompatStatic("Output & Logging", classes="settings-card-title")
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Debug logging",
                                                id="settings-toggle-debug",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "", id="settings-label-debug", classes="setup-row-label"
                                            )
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Run log retention",
                                                id="settings-edit-output-retention",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "",
                                                id="settings-label-output-retention",
                                                classes="setup-row-label",
                                            )
                                    with Vertical(id="settings-group-updates", classes="settings-group-box"):
                                        yield _CompatStatic("Updates", classes="settings-card-title")
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Update checks",
                                                id="settings-toggle-updates",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "", id="settings-label-updates", classes="setup-row-label"
                                            )
                                        with Vertical(classes="settings-row"):
                                            yield Button(
                                                "Check now",
                                                id="settings-check-updates",
                                                classes="raised-button settings-row-button",
                                            )
                                            yield _CompatStatic(
                                                "", id="settings-label-update-status", classes="setup-row-label"
                                            )
                    with Horizontal(id="results-browser", classes="is-hidden"):
                        with Vertical(id="results-runs-section"):
                            with Horizontal(id="results-runs-actions"):
                                yield Button(
                                    "Delete run",
                                    id="results-delete-run",
                                    classes="raised-button results-header-button",
                                    disabled=True,
                                )
                            with Vertical(id="results-runs-col"):
                                yield _CompatStatic("Previous Runs", id="results-runs-title")
                                yield ListView(id="results-runs-list")
                        with Vertical(id="results-detail-section"):
                            with Horizontal(id="results-tabs"):
                                yield Button(
                                    "Expand all",
                                    id="results-expand-all",
                                    classes="raised-button results-header-button",
                                )
                                yield Button(
                                    "Collapse all",
                                    id="results-collapse-all",
                                    classes="raised-button results-header-button",
                                )
                            with Horizontal(id="results-module-browser"):
                                with Vertical(id="results-tree-host"):
                                    yield _CompatStatic("Modules", classes="results-pane-title")
                                with Vertical(id="results-findings-host"):
                                    yield _CompatStatic("Findings", classes="results-pane-title")
                    with Horizontal(id="output-browser", classes="is-hidden"):  # noqa: SIM117
                        with Vertical(id="output-section"):
                            with Vertical(id="output-group", classes="settings-group-box"):
                                yield _CompatStatic("Change Review", classes="settings-card-title")
                                yield _CompatStatic(
                                    "Generate a Change Review for the open configuration. You choose "
                                    "the output folder, then the review writes one HTML report per target.",
                                    id="output-description",
                                )
                                yield _CompatStatic("", id="output-last-review")
                                with Vertical(classes="settings-row"):
                                    yield Button(
                                        "Generate Change Review",
                                        id="output-generate-change-review",
                                        classes="raised-button settings-row-button",
                                    )
                    with Vertical(id="plugins-browser", classes="is-hidden"):
                        with Horizontal(id="plugins-toolbar"):
                            yield Button(
                                "Install plugin...",
                                id="plugins-install",
                                classes="raised-button settings-row-button",
                            )
                            yield Button(
                                "Disable",
                                id="plugins-disable",
                                classes="raised-button settings-row-button",
                                disabled=True,
                            )
                            yield Button(
                                "Remove",
                                id="plugins-remove",
                                classes="raised-button settings-row-button",
                                disabled=True,
                            )
                        with Horizontal(id="plugins-panels"):
                            with Vertical(id="plugins-list-section"):
                                yield _CompatStatic("Installed plugins", id="plugins-list-title")
                                yield _CompatStatic("No plugins installed", id="plugins-empty")
                                yield ListView(id="plugins-listview")
                            with Vertical(id="plugins-detail-section"):
                                yield _CompatStatic("Plugin details", id="plugins-detail-title")
                                with VerticalScroll(id="plugins-detail-scroll"):
                                    yield _CompatStatic("", id="plugins-detail")
            with Vertical(id="interaction-host"):
                pass
        with Horizontal(id="status-bar"):
            yield _CompatStatic("", id="status-project")
            yield _CompatStatic("", id="status-progress")
            yield _CompatStatic("", id="status-message")
            yield _CompatStatic("", id="status-summary", classes="summary-strip")
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_status_layout(self.size.width)
        self._refresh_view()
        self._refresh_shell_state()
        self._clear_session_output()
        opened_only_configuration = self._auto_open_only_configuration()
        if not opened_only_configuration:
            self._write_output(
                "Welcome to SattLint.\n\n"
                "No configuration is open yet. Use Open Configuration or New Configuration in the top bar "
                "to load or create a configuration, then configure its setup and run analyses."
            )
        self._refresh_settings_width_class(self.size.width)
        if not opened_only_configuration:
            self._focus_startup_control()
        if not update_checks_disabled():
            self._start_update_check()
        # Start the stdin EOF watcher only after the app is running.
        # Starting it before run() means call_from_thread raises
        # RuntimeError("App is not running") when stdin is already at EOF.
        threading.Thread(
            target=_watch_stdin_for_eof,
            args=(self,),
            name="sattlint-stdin-eof-watcher",
            daemon=True,
        ).start()

    def on_resize(self, event: Resize) -> None:
        self._refresh_settings_width_class(event.size.width)
        self._refresh_status_layout(event.size.width)

    def _refresh_status_layout(self, width: int) -> None:
        """Switch the status bar between the compact, medium, and full layouts."""
        self._status_compact = width < _STATUS_COMPACT_WIDTH
        self._status_medium = _STATUS_COMPACT_WIDTH <= width < _STATUS_FULL_WIDTH
        try:
            status_bar = self.query_one("#status-bar", Horizontal)
        except (NoMatches, WrongType):
            status_bar = None
        if status_bar is not None:
            status_bar.set_class(self._status_compact, "compact")
        self._refresh_summary()

    def _refresh_settings_width_class(self, width: int) -> None:
        try:
            browser = self.query_one("#settings-browser")
        except (NoMatches, WrongType):
            return
        browser.set_class(width < 100, "narrow")

    def _start_update_check(self, *, force: bool = False) -> None:
        """Check for a newer release in the background and report it."""
        updates = self._cfg.get("updates")
        enabled = bool(updates.get("enabled", True)) if updates else True

        def _run() -> None:
            status = check_for_update(refresh=True, force=force, enabled=enabled)
            self._call_on_ui(self._apply_update_status, status)

        threading.Thread(target=_run, name="sattlint-update-check", daemon=True).start()

    def _apply_update_status(self, status: UpdateStatus | None) -> None:
        self._update_status = status
        if status is not None and status.advisory is not None:
            self._write_output(status.advisory)
        self._refresh_view()

    def _view_state(self, view_name: str) -> _ShellViewState:
        return self._VIEW_REGISTRY.get(view_name, self._VIEW_REGISTRY["analyze"])


SattLintTextualAppImpl.__name__ = "SattLintTextualApp"
SattLintTextualAppImpl.__qualname__ = "SattLintTextualApp"
SattLintTextualApp = SattLintTextualAppImpl


def _watch_stdin_for_eof(app: SattLintTextualApp) -> None:
    """Exit the app when stdin reaches EOF (e.g. the PTY master was closed).

    Textual's Linux input thread spins perpetually on stdin EOF because its
    outer event loop keeps polling a readable-but-empty file descriptor. This
    watcher detects the hangup via poll() and exits the app cleanly.
    """
    if os.name == "nt":
        return
    try:
        fd = sys.stdin.fileno()
    except (OSError, ValueError):
        return
    poller = select.poll()
    poller.register(fd, select.POLLHUP | select.POLLERR)
    while True:
        try:
            events = poller.poll(500)
        except OSError:
            return
        for _event_fd, event in events:
            if event & (select.POLLHUP | select.POLLERR):
                with contextlib.suppress(RuntimeError):
                    # App may have exited between poll and call_from_thread.
                    app.call_from_thread(app.exit)
                return


def run_textual_shell(
    cfg: ConfigDict,
    *,
    summarize_targets_fn: Callable[[ConfigDict], str],
    get_help_text_fn: Callable[[ConfigDict], str] | None = None,
    save_config_fn: Callable[[Path, ConfigDict], None],
    config_path: Path | None,
    quit_app_error: type[BaseException],
    analysis_handlers: dict[str, Callable[..., object]] | None = None,
    get_enabled_analyzers_fn: Callable[[], Sequence[AnalyzerSpec]] | None = None,
    has_analyzed_targets_fn: Callable[[ConfigDict], bool] | None = None,
    refresh_ast_cache_fn: Callable[..., bool] | None = None,
    probe_report_cache_fn: Callable[..., bool] | None = None,
    prewarm_report_cache_fn: Callable[..., bool] | None = None,
    set_textual_menu_interaction_fn: Callable[[MenuInteraction | None], None] | None = None,
    clear_textual_menu_interaction_fn: Callable[[], None] | None = None,
) -> None:
    from ..application import prewarm as prewarm_application  # noqa: PLC0415
    from ..plugins.state import configure_registry_disabled_plugins  # noqa: PLC0415

    configure_registry_disabled_plugins()
    textual_app = SattLintTextualApp(
        cfg=cfg,
        summarize_targets_fn=summarize_targets_fn,
        analysis_handlers=analysis_handlers,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        refresh_ast_cache_fn=refresh_ast_cache_fn,
        probe_report_cache_fn=(
            prewarm_application.report_cache_needs_prewarm if probe_report_cache_fn is None else probe_report_cache_fn
        ),
        prewarm_report_cache_fn=(
            prewarm_application.prewarm_project_reports_in_subprocess
            if prewarm_report_cache_fn is None
            else prewarm_report_cache_fn
        ),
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
