# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Shell chrome, keybindings, session output, and navigation."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from textual.css.query import NoMatches
from textual.css.stylesheet import Stylesheet
from textual.geometry import Offset
from textual.selection import Selection
from textual.widgets import Button, Footer

from sattlint import ui as app_textual
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_app as app_textual_module
from sattlint.ui import _app_textual_settings as app_textual_settings_module
from sattlint.ui import _app_textual_setup as app_textual_setup_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
from sattlint.ui._app_textual_shared import _CompatStatic
from tests.helpers.app_textual_support import (
    MINIMUM_TERMINAL_SIZE,
    assert_button_labels_not_wrapped,
    assert_no_content_clipped_horizontally,
    assert_no_content_clipped_outside_visible_area,
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    query_any_screen,
    screen_row_bgcolors,
    typed_cfg,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_top_chrome_removes_banner_and_mounts_summary_strip() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert len(list(app_instance.query("#shell-banner"))) == 0
            assert len(list(app_instance.query("#status-summary"))) == 1
            assert len(list(app_instance.query("#status-progress"))) == 1
            assert app_instance.query_one("#status-project") is not None
            assert app_instance.query_one("#nav-tab-analyze") is not None

    asyncio.run(_run())


def test_textual_toolbar_is_available_with_summary_strip() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({"analyzed_programs_and_libraries": ["Target1", "Target2"]}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            summary_text = str(getattr(app_instance.query_one("#status-summary"), "renderable", ""))
            assert "No configuration open" in summary_text
            assert str(getattr(app_instance.query_one("#status-project"), "renderable", "")) == "No configuration"
            assert app_instance.query_one("#nav-tabs") is not None
            assert app_instance.query_one("#nav-tab-analyze") is not None
            output_pane = app_instance.query_one("#output-pane")

            assert output_pane.size.width > 0

    asyncio.run(_run())


def test_textual_quit_keybinding_does_not_crash() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+q")
            await pilot.pause()

            # The binding exits the app cleanly instead of leaving the loop running.
            assert app_instance.is_running is False

    asyncio.run(_run())


def test_textual_ctrl_c_copy_binding_copies_run_log() -> None:
    async def _run() -> None:
        copied: list[str] = []
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )
        app_instance.copy_to_clipboard = lambda text: copied.append(text)

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+c")
            await pilot.pause()

            output_text = getattr(app_instance.query_one("#output"), "text", "")
            status_text = str(app_instance.query_one("#status-message", _CompatStatic).renderable)
            assert copied
            assert "Welcome to SattLint." in copied[-1]
            assert copied[-1] in getattr(app_instance.query_one("#output"), "text", "")
            assert "Copied all Run log because no text was selected." in status_text
            assert "Copied all Run log because no text was selected." not in output_text

    asyncio.run(_run())


def test_textual_ctrl_c_copies_the_run_log_selection() -> None:
    async def _run() -> None:
        copied: list[str] = []
        app_instance = make_textual_app()
        app_instance.copy_to_clipboard = lambda text: copied.append(text)

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()
            output = app_instance.query_one("#output", app_textual_shared_module._SessionOutputLog)
            app_instance._write_output("first line\nsecond line")
            await pilot.pause()

            text_widget = app_instance.query_one("#output-text", _CompatStatic)
            lines = str(text_widget.renderable).splitlines()
            row = next(index for index, line in enumerate(lines) if line.startswith("second line"))
            app_instance.screen.selections = {text_widget: Selection(Offset(0, row), Offset(6, row))}
            await pilot.pause()
            await pilot.press("ctrl+c")
            await pilot.pause()

            assert output.selected_text == "second"
            assert copied[-1] == "second"

    asyncio.run(_run())


def test_textual_help_menu_opens_help_dialog() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(Button("", id="menu-help")))
            await pilot.pause()

            help_dialog = query_any_screen(app_instance, "#help-dialog")
            help_body = str(query_any_screen(app_instance, "#help-dialog-body-text").renderable)
            assert "Keyboard Shortcuts" in help_body
            assert "Copy log" in help_body
            assert "About SattLint" in help_body
            assert "█████████" in help_body
            assert help_dialog.region.x > 0
            assert help_dialog.region.y > 0
            assert help_dialog.size.width < app_instance.size.width
            assert help_dialog.size.height < app_instance.size.height

            help_screen = app_instance.screen
            assert help_screen.styles.background.a < 1
            menubar_colors = screen_row_bgcolors(app_instance, 0)
            assert menubar_colors
            menubar_triplets: list[tuple[int, int, int]] = []
            for color in menubar_colors:
                triplet = color.triplet
                assert triplet is not None
                menubar_triplets.append((triplet.red, triplet.green, triplet.blue))
            assert all(t != (18, 18, 18) for t in menubar_triplets), "app must be visible behind the popup, not black"
            assert all(t != (230, 222, 203) for t in menubar_triplets), "app behind the popup should be dimmed"

    asyncio.run(_run())


def test_textual_shell_bindings_exclude_save_and_toggle_hotkeys() -> None:
    keys = {key for key, _action, _desc in app_textual_shared_module.APP_SHELL_BINDINGS}
    assert "ctrl+s" not in keys
    assert "ctrl+o" not in keys


def test_textual_session_output_preserves_manual_scroll_position_on_new_output() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            output = app_instance.query_one("#output")
            for index in range(40):
                app_instance._write_output(f"line {index}")
            await pilot.pause()

            output.scroll_to(y=0, animate=False, force=True)
            await pilot.pause()
            scrolled_y = output.scroll_y

            app_instance._write_output("line after manual scroll")
            await pilot.pause()

            assert output.scroll_y == scrolled_y
            assert output.max_scroll_y > output.scroll_y

    asyncio.run(_run())


def test_textual_session_output_keeps_following_when_already_at_bottom() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            output = app_instance.query_one("#output")
            for index in range(40):
                app_instance._write_output(f"line {index}")
            await pilot.pause()

            output.scroll_end(animate=False)
            await pilot.pause()

            app_instance._write_output("line at bottom")
            await pilot.pause()

            assert output.scroll_y == output.max_scroll_y

    asyncio.run(_run())


def test_textual_toolbar_navigation_switches_view_without_starting_action(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    started: list[str] = []

    monkeypatch.setattr(app_instance, "_start_action", lambda *args, **kwargs: started.append("started"))

    app_instance._handle_toolbar_action("action-setup")

    assert app_instance._active_view == "setup"
    assert app_instance._busy is False
    assert started == []


def test_textual_menu_file_actions_respect_the_busy_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    opened: list[str] = []
    messages: list[str] = []
    app_instance._busy = True
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda **_kwargs: opened.append("open"))
    monkeypatch.setattr(app_instance, "_new_project", lambda: opened.append("new"))
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(str(text)))

    app_instance._handle_toolbar_action("menu-file-open-project")
    app_instance._handle_toolbar_action("menu-file-new-project")

    assert opened == []
    assert messages == ["Another action is still running. Wait for it to finish first."] * 2

    app_instance._busy = False
    app_instance._handle_toolbar_action("menu-file-open-project")
    app_instance._handle_toolbar_action("menu-file-new-project")

    assert opened == ["open", "new"]


def test_textual_toolbar_help_action_opens_help_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    launched: list[tuple[str, str, bool]] = []

    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, _action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False: launched.append(
            (label, action_id, marks_dirty or clear_dirty_on_success)
        ),
    )
    popups: list[str] = []
    monkeypatch.setattr(app_instance, "_open_help_popup", lambda: popups.append("help"))

    app_instance._handle_toolbar_action("action-help")

    assert popups == ["help"]
    assert launched == []


def test_textual_f1_opens_help_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        opened: list[str] = []
        monkeypatch.setattr(app_instance, "_open_help_popup", lambda: opened.append("help"))

        async with app_instance.run_test() as pilot:
            await pilot.press("f1")
            await pilot.pause()

        assert opened == ["help"]

    asyncio.run(_run())


def test_textual_help_lists_the_f1_shortcut(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    shown: list[str] = []
    monkeypatch.setattr(app_instance, "_show_help_modal", lambda text: shown.append(text))

    app_instance._open_help_popup()

    assert shown
    assert "f1" in shown[0].casefold()


def test_textual_open_configuration_disabled_without_saved_configurations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    monkeypatch.setattr("sattlint.config.get_projects_dir", lambda: projects_dir)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            open_button = app_instance.query_one("#menu-file-open-project", Button)
            assert open_button.disabled is True

            (projects_dir / "Demo.slproj").write_text("", encoding="utf-8")
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert open_button.disabled is False

    asyncio.run(_run())


def test_textual_shell_defaults_to_truecolor_console() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})

    assert app_instance.console.color_system == "truecolor"


def test_textual_toolbar_key_switches_routed_view() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            assert str(getattr(app_instance.query_one("#view-title"), "renderable", "")) == "Analyze"

            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance._active_view == "setup"
            assert str(getattr(app_instance.query_one("#view-title"), "renderable", "")) == "Configuration Settings"
            assert app_instance.query_one("#nav-tab-setup").has_class("nav-tab-active") is True

    asyncio.run(_run())


def test_textual_toolbar_keys_switch_views_while_busy() -> None:
    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )
        opened_help: list[str] = []
        app_instance._open_help_popup = lambda: opened_help.append("help")  # type: ignore[method-assign]

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Analyzer checks"
            app_instance._refresh_shell_state()
            await pilot.pause()

            await pilot.press("ctrl+4")
            await pilot.pause()

            assert app_instance._active_view == "settings"

            await pilot.press("f1")
            await pilot.pause()

            assert opened_help == ["help"]
            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Another action is still running. Wait for it to finish first." not in output_text

    asyncio.run(_run())


def test_textual_shell_does_not_write_startup_ast_cache_output() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Initial AST loading log:" not in output_text
            assert "AST cache" not in output_text
            assert "Welcome to SattLint." in output_text

    asyncio.run(_run())


def test_textual_app_uses_explicit_mixins() -> None:
    assert issubclass(app_textual_module.SattLintTextualApp, app_textual_actions_module._TextualActionsMixin)
    assert issubclass(app_textual_module.SattLintTextualApp, app_textual_setup_module._TextualSetupMixin)
    assert issubclass(app_textual_module.SattLintTextualApp, app_textual_module._TextualAnalyzeMixin)
    assert issubclass(app_textual_module.SattLintTextualApp, app_textual_settings_module._TextualSettingsMixin)


def test_textual_toolbar_actions_are_ignored_while_interaction_screen_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    started: list[str] = []

    monkeypatch.setattr(app_instance, "_interaction_screen_active", lambda: True)
    monkeypatch.setattr(app_instance, "_start_action", lambda *args, **kwargs: started.append("started"))

    app_instance._handle_toolbar_action("action-analyze")

    assert started == []


def test_textual_menu_definitions_have_open_and_new_but_not_save() -> None:
    labels = [label for label, _action_id in app_textual_shared_module.MENU_DEFINITIONS]
    assert "Open Configuration" in labels
    assert "New Configuration" in labels
    assert "Save Configuration" not in labels
    action_ids = [action_id for _label, action_id in app_textual_shared_module.MENU_DEFINITIONS]
    assert "menu-file-open-project" in action_ids
    assert "menu-file-new-project" in action_ids
    assert "menu-file-save-project" not in action_ids


def test_textual_no_project_gates_analyze_setup_and_results() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert app_instance._project_loaded() is False
            analyzer_notice = str(next(iter(app_instance.query_one("#analyze-list-host").children)).renderable)
            assert "No configuration is open" in analyzer_notice
            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", False) is True

            await pilot.press("ctrl+3")
            await pilot.pause()
            setup_item = next(iter(app_instance.query_one("#setup-target-listview").children))
            setup_notice = str(next(iter(setup_item.children)).renderable)
            assert "No configuration is open" in setup_notice
            assert getattr(app_instance.query_one("#setup-edit-program-dir"), "disabled", False) is True
            assert getattr(app_instance.query_one("#setup-edit-abb-dir"), "disabled", False) is True
            assert getattr(app_instance.query_one("#setup-edit-other-lib-dirs"), "disabled", False) is True
            assert getattr(app_instance.query_one("#setup-edit-icf-dir"), "disabled", False) is True
            assert getattr(app_instance.query_one("#setup-toggle-mode"), "disabled", False) is True

            await pilot.press("ctrl+2")
            await pilot.pause()
            results_item = next(iter(app_instance.query_one("#results-runs-list").children))
            results_notice = str(next(iter(results_item.children)).renderable)
            assert "No configuration is open" in results_notice

            # Settings stays usable without a project.
            await pilot.press("ctrl+4")
            await pilot.pause()
            assert getattr(app_instance.query_one("#settings-toggle-run-history"), "disabled", False) is False

    asyncio.run(_run())


# Platform-specific constants. Pyright narrows types inside os.name guards,
# so POSIX-only APIs are safe inside the else branch. See
# src/sattlint/application/cancellation.py for the production pattern.
if os.name == "nt":
    _SIGKILL: signal.Signals = signal.SIGTERM
    _POLLHUP: int = 0
    _POLLERR: int = 0
    _POLLIN: int = 0
else:
    _SIGKILL = signal.SIGKILL
    _POLLHUP = select.POLLHUP
    _POLLERR = select.POLLERR
    _POLLIN = select.POLLIN


# Tests that patch select.poll require the attribute to exist. On Windows,
# select.poll does not exist, so these tests are skipped.
_requires_poll = pytest.mark.skipif(os.name == "nt", reason="select.poll is POSIX-only")


def test_watch_stdin_for_eof_returns_on_win32() -> None:
    """The watcher returns immediately on Windows."""
    with patch.object(os, "name", "nt"):
        app = SimpleNamespace(call_from_thread=lambda *args: None, exit=lambda: None)
        app_textual_module._watch_stdin_for_eof(app)  # type: ignore[arg-type]


def test_watch_stdin_for_eof_returns_on_fileno_error() -> None:
    """The watcher returns when stdin.fileno() raises."""
    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", side_effect=OSError("bad fd")),
    ):
        app = SimpleNamespace(call_from_thread=lambda *args: None, exit=lambda: None)
        app_textual_module._watch_stdin_for_eof(app)  # type: ignore[arg-type]


@_requires_poll
def test_watch_stdin_for_eof_returns_on_poll_error() -> None:
    """The watcher returns when poller.poll() raises OSError."""

    class _FailingPoller:
        def register(self, fd: int, flags: int) -> None:
            pass

        def poll(self, timeout: int) -> list[tuple[int, int]]:
            raise OSError("poll failed")

    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", return_value=0),
        patch.object(select, "poll", return_value=_FailingPoller()),
    ):
        app = SimpleNamespace(call_from_thread=lambda *args: None, exit=lambda: None)
        app_textual_module._watch_stdin_for_eof(app)  # type: ignore[arg-type]


@_requires_poll
def test_watch_stdin_for_eof_exits_on_pollhup() -> None:
    """The watcher calls app.exit() when POLLHUP is detected."""
    exit_calls: list[bool] = []

    class _HupPoller:
        def register(self, fd: int, flags: int) -> None:
            pass

        def poll(self, timeout: int) -> list[tuple[int, int]]:
            return [(0, _POLLHUP)]

    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", return_value=0),
        patch.object(select, "poll", return_value=_HupPoller()),
    ):

        class _App:
            def call_from_thread(self, fn: object) -> None:
                exit_calls.append(True)

            def exit(self) -> None:
                pass

        app_textual_module._watch_stdin_for_eof(_App())  # type: ignore[arg-type]
    assert exit_calls == [True]


@_requires_poll
def test_watch_stdin_for_eof_exits_on_pollerr() -> None:
    """The watcher calls app.exit() when POLLERR is detected."""
    exit_calls: list[bool] = []

    class _ErrPoller:
        def register(self, fd: int, flags: int) -> None:
            pass

        def poll(self, timeout: int) -> list[tuple[int, int]]:
            return [(0, _POLLERR)]

    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", return_value=0),
        patch.object(select, "poll", return_value=_ErrPoller()),
    ):

        class _App:
            def call_from_thread(self, fn: object) -> None:
                exit_calls.append(True)

            def exit(self) -> None:
                pass

        app_textual_module._watch_stdin_for_eof(_App())  # type: ignore[arg-type]
    assert exit_calls == [True]


@_requires_poll
def test_watch_stdin_for_eof_continues_on_non_hup_events() -> None:
    """The watcher keeps polling when events don't include POLLHUP/POLLERR.

    Covers the loop-continue branch arcs: for-loop iterates without matching,
    then while-loop polls again.
    """
    exit_calls: list[bool] = []
    poll_count = 0

    class _MixedPoller:
        def register(self, fd: int, flags: int) -> None:
            pass

        def poll(self, timeout: int) -> list[tuple[int, int]]:
            nonlocal poll_count
            poll_count += 1
            if poll_count == 1:
                return [(0, _POLLIN)]
            return [(0, _POLLHUP)]

    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", return_value=0),
        patch.object(select, "poll", return_value=_MixedPoller()),
    ):

        class _App:
            def call_from_thread(self, fn: object) -> None:
                exit_calls.append(True)

            def exit(self) -> None:
                pass

        app_textual_module._watch_stdin_for_eof(_App())  # type: ignore[arg-type]
    assert exit_calls == [True]
    assert poll_count == 2


@_requires_poll
def test_watch_stdin_for_eof_suppresses_runtime_error_when_app_not_running() -> None:
    """The watcher suppresses RuntimeError from call_from_thread during shutdown.

    When the app is already exiting, call_from_thread raises
    RuntimeError("App is not running"). The contextlib.suppress guard
    prevents this expected shutdown race from crashing the watcher thread.
    """

    class _HupPoller:
        def register(self, fd: int, flags: int) -> None:
            pass

        def poll(self, timeout: int) -> list[tuple[int, int]]:
            return [(0, _POLLHUP)]

    with (
        patch.object(os, "name", "posix"),
        patch.object(sys.stdin, "fileno", return_value=0),
        patch.object(select, "poll", return_value=_HupPoller()),
    ):

        class _App:
            def call_from_thread(self, fn: object) -> None:
                raise RuntimeError("App is not running")

            def exit(self) -> None:
                pass

        # Should not raise: the contextlib.suppress guard catches RuntimeError
        app_textual_module._watch_stdin_for_eof(_App())  # type: ignore[arg-type]


def _set_pdeathsig() -> None:
    """Kill the child when the parent dies (prevents orphaned processes)."""
    if os.name == "nt":
        return
    import ctypes  # noqa: PLC0415

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    pr_set_pdeathsig = 1
    libc.prctl(pr_set_pdeathsig, _SIGKILL, 0, 0, 0)


def _cleanup_pty_process(process: subprocess.Popen[bytes], master: int) -> None:
    """Kill the process group and close the PTY master."""
    if process.poll() is None:
        if os.name == "nt":
            process.terminate()
        else:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                process.kill()
            else:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    process.kill()
            process.wait(timeout=5)
    os.close(master)


@pytest.mark.integration
@pytest.mark.slow
def test_textual_shell_does_not_crash_within_window(tmp_path: Path) -> None:
    """End-to-end smoke test: launch the real ``sattlint`` CLI in a pseudo-terminal and assert
    the Textual shell is still alive after a bounded window.

    Guards the on-mount startup path (e.g. the ``_analysis_handlers`` wiring bug that crashed
    ``on_mount`` shortly after launch) which the in-process unit tests do not exercise.
    """
    if sys.platform == "win32":
        pytest.skip("pty-based subprocess smoke test is POSIX-only")
    import pty  # noqa: PLC0415 - POSIX-only; guarded by the win32 skip above

    window_seconds = 5

    master, slave = pty.openpty()
    try:
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        env["COLUMNS"] = "100"
        env["LINES"] = "30"
        # The child must not read or write the developer's configuration or
        # cache; every per-user location points at this test's temp directory.
        env["HOME"] = str(tmp_path)
        env["USERPROFILE"] = str(tmp_path)
        env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
        env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
        env["APPDATA"] = str(tmp_path / "appdata")
        # The child runs in ``tmp_path``. A relative ``PYTHONPATH=src`` would
        # resolve against that directory and import a stale installed package
        # instead of this checkout.
        python_path_entries = [str(Path(__file__).resolve().parents[2] / "src")]
        for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep):
            if not entry:
                continue
            entry_path = Path(entry)
            if not entry_path.is_absolute():
                entry_path = (Path.cwd() / entry_path).resolve()
            python_path_entries.append(str(entry_path))
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(python_path_entries))
        process = subprocess.Popen(
            [sys.executable, "-m", "sattlint"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            cwd=tmp_path,
            close_fds=True,
            start_new_session=True,
            preexec_fn=_set_pdeathsig,
        )
    finally:
        os.close(slave)

    try:
        deadline = time.monotonic() + window_seconds
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            readable, _, _ = select.select([master], [], [], 0.25)
            if readable:
                with contextlib.suppress(OSError):
                    os.read(master, 4096)

        assert process.poll() is None, (
            f"sattlint exited with code {process.poll()} within {window_seconds}s (crashed during Textual startup)"
        )
    finally:
        _cleanup_pty_process(process, master)


def test_textual_no_content_clipped_outside_visible_area() -> None:
    def _assert_layout(app_instance: app_textual.SattLintTextualApp) -> None:
        assert_no_content_clipped_outside_visible_area(app_instance)
        assert_no_content_clipped_horizontally(app_instance)
        assert_button_labels_not_wrapped(app_instance)

    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="timing", name="Timing", description="Timing checks.", category="correctness"),
                SimpleNamespace(key="state-inference", name="State inference", description="", category="correctness"),
            ]
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()
            _assert_layout(app_instance)

            for key in ("ctrl+2", "ctrl+3", "ctrl+4", "ctrl+5", "ctrl+1"):
                await pilot.press(key)
                await pilot.pause()
                _assert_layout(app_instance)

            await pilot.press("?")
            await pilot.pause()
            _assert_layout(app_instance)
            await pilot.press("escape")
            await pilot.pause()

            app_instance._show_error_modal("Failed to load target", "\n".join(f"line {i}" for i in range(30)))
            await pilot.pause()
            _assert_layout(app_instance)

        # The layout checks above are the assertions; the final modal is now open.
        assert app_instance._error_modal_active is True

    asyncio.run(_run())


def test_ui_static_treats_untrusted_text_as_plain_text() -> None:
    static = _CompatStatic("[bold]not markup[/bold] and [unclosed")

    assert str(static.renderable) == "[bold]not markup[/bold] and [unclosed"


def test_textual_analyzer_focus_keeps_the_session_log() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                )
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._write_output("run output that must survive")
            app_instance._analyze_focused_entry_id = "comment-code"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()

            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "run output that must survive" in output_text
            assert "Analyzer: Commented-out code" not in output_text
            detail_text = str(app_instance.query_one("#analyze-detail").renderable)
            assert "Analyzer: Commented-out code" in detail_text

    asyncio.run(_run())


def test_textual_shell_uses_the_documented_view_and_setting_labels() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            nav_labels = {str(tab.id): str(getattr(tab, "renderable", "")) for tab in app_instance.query(".nav-tab")}
            assert nav_labels["nav-tab-setup"] == "Configuration Settings"
            assert nav_labels["nav-tab-settings"] == "App Settings"
            assert str(app_instance.query_one("#settings-toggle-run-history").label) == "Run history"
            assert str(app_instance.query_one("#settings-edit-run-history-limit").label) == "Run history limit"

    asyncio.run(_run())


def test_textual_clearing_the_session_log_forgets_pending_target_errors() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._pending_error_target_name = "OldTarget"
            app_instance._last_output_target_name = "OldTarget"

            app_instance._clear_session_output()

            assert app_instance._pending_error_target_name is None
            assert app_instance._last_output_target_name is None

    asyncio.run(_run())


def test_textual_chrome_project_label_shows_project_name() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            label = str(app_instance.query_one("#status-project").renderable)
            assert "project-1" in label

    asyncio.run(_run())


def test_textual_chrome_project_label_falls_back_without_project() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert str(app_instance.query_one("#status-project").renderable) == "No configuration"

    asyncio.run(_run())


def test_textual_status_line_is_visible_on_all_five_views() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()
            app_instance.set_status("Status visible on every view. " * 8, "info")
            await pilot.pause()
            long_message = app_instance.query_one("#status-message", _CompatStatic)
            assert long_message.region.height == 1
            assert "Status visible on every view." in str(long_message.renderable)

            for key in ("ctrl+1", "ctrl+2", "ctrl+3", "ctrl+4", "ctrl+5"):
                await pilot.press(key)
                await pilot.pause()
                message = app_instance.query_one("#status-message", _CompatStatic)
                assert message.display is True
                assert "Status visible on every view." in str(message.renderable)
                assert message.region.height == 1
                assert message.region.width > 0
                footer = app_instance.query_one(Footer)
                assert footer.region.height > 0
                assert footer.region.y >= message.region.bottom

    asyncio.run(_run())


def test_textual_status_message_survives_a_view_switch_until_replaced() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance.set_status("First message.", "info")
            await pilot.pause()

            await pilot.press("ctrl+2")
            await pilot.pause()
            assert "First message." in str(app_instance.query_one("#status-message", _CompatStatic).renderable)

            await pilot.press("ctrl+1")
            await pilot.pause()
            assert "First message." in str(app_instance.query_one("#status-message", _CompatStatic).renderable)

            app_instance.set_status("Second message.", "warning")
            await pilot.pause()
            assert "Second message." in str(app_instance.query_one("#status-message", _CompatStatic).renderable)
            assert "First message." not in str(app_instance.query_one("#status-message", _CompatStatic).renderable)

    asyncio.run(_run())


def test_textual_status_message_levels_use_distinct_styling() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.set_status("Saved.", "success")
            await pilot.pause()
            success = app_instance.query_one("#status-message", _CompatStatic)
            assert success.has_class("status-success")
            assert "\u2713" in str(success.renderable)

            app_instance.set_status("Careful.", "warning")
            await pilot.pause()
            warning = app_instance.query_one("#status-message", _CompatStatic)
            assert warning.has_class("status-warning")
            assert "!" in str(warning.renderable)

            app_instance.set_status("Broken.", "error")
            await pilot.pause()
            error = app_instance.query_one("#status-message", _CompatStatic)
            assert error.has_class("status-error")
            assert "\u2717" in str(error.renderable)

    asyncio.run(_run())


def test_textual_live_progress_wins_over_the_status_message() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance.set_status("Last message.", "warning")
            await pilot.pause()
            assert app_instance.query_one("#status-message", _CompatStatic).display is True

            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._refresh_shell_state()
            await pilot.pause()
            assert app_instance.query_one("#status-message", _CompatStatic).display is False
            assert app_instance.query_one("#status-progress").display is True

            app_instance._busy = False
            app_instance._refresh_shell_state()
            await pilot.pause()
            assert app_instance.query_one("#status-message", _CompatStatic).display is True
            assert "Last message." in str(app_instance.query_one("#status-message", _CompatStatic).renderable)

    asyncio.run(_run())


def test_textual_run_log_rename_and_collapse_toggle() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="timing", name="Timing", description="Timing checks.", category="correctness")
            ]
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()
            assert str(app_instance.query_one("#output-title").renderable) == "Run log"
            assert str(app_instance.query_one("#settings-edit-output-retention").label) == "Run log retention"

            output_pane = app_instance.query_one("#output-pane")
            browser = app_instance.query_one("#analyze-browser")
            detail = app_instance.query_one("#analyze-detail-scroll")
            analyze_right = app_instance.query_one("#analyze-right")
            assert output_pane.has_class("is-hidden") is False
            shown_detail_height = detail.region.height
            browser_width = browser.region.width

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-toggle-output")))
            await pilot.pause()
            assert output_pane.has_class("is-hidden") is True
            assert detail.region.height > shown_detail_height
            # With the log hidden the detail fills the pane to its bottom edge.
            assert detail.region.bottom == analyze_right.region.bottom
            assert browser.region.width == browser_width
            assert str(app_instance.query_one("#analyze-toggle-output").label) == "Show log"

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-toggle-output")))
            await pilot.pause()
            assert output_pane.has_class("is-hidden") is False
            assert detail.region.height == shown_detail_height
            assert str(app_instance.query_one("#analyze-toggle-output").label) == "Hide log"

    asyncio.run(_run())


def test_textual_analysis_finish_points_to_results() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._finish_analysis_run(SimpleNamespace(run_id="stored-run"))
            await pilot.pause()

            assert "View findings in Results" in app_instance._status_message
            assert any("View findings in Results" in line for line in app_instance._session_output_lines)

    asyncio.run(_run())


def test_textual_refresh_view_raises_when_required_widget_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            def _raise_missing(*_args: object, **_kwargs: object) -> object:
                raise NoMatches("missing view host")

            monkeypatch.setattr(app_instance, "query_exactly_one", _raise_missing, raising=False)
            monkeypatch.setattr(app_instance, "query_one", _raise_missing)

            with pytest.raises(NoMatches, match="missing view host"):
                app_instance._refresh_view()

    asyncio.run(_run())


def test_a_missing_shell_stylesheet_falls_back_to_the_default(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A wheel without its package data must still let the shell import."""

    with caplog.at_level(logging.WARNING, logger=app_textual_shared_module.__name__):
        fallback = app_textual_shared_module.load_shell_css(tmp_path / "missing.tcss")

    assert fallback == app_textual_shared_module.DEFAULT_SHELL_CSS
    assert "missing.tcss" in caplog.text
    # The fallback has to be parseable, not merely non-empty, so the app can
    # still start on Textual's CSS pipeline.
    Stylesheet().add_source(fallback)
