# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Dialogs, error modals, and the AST refresh modal."""

from __future__ import annotations

import asyncio
import logging
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar, cast

import pytest
from textual.app import App, ComposeResult
from textual.css.query import NoMatches, WrongType
from textual.screen import Screen
from textual.widgets import Button, Input
from textual.widgets._directory_tree import DirEntry as _DirEntry

from sattlint import ui as app_textual
from sattlint.analyzers.framework import AnalyzerSpec
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
from sattlint.ui import _app_textual_widgets as app_textual_widgets_module
from sattlint.ui._app_textual_shared import _CompatStatic
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    query_any_screen,
    typed_cfg,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_ast_refresh_modal_renders_only_the_status_tail() -> None:
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    modal._status_lines = [f"line {index}" for index in range(modal._RENDERED_STATUS_TAIL + 25)]

    rendered = modal._render_status_text()

    assert "25 earlier line(s) hidden" in rendered
    assert rendered.endswith(f"line {modal._RENDERED_STATUS_TAIL + 24}")
    assert "line 0\n" not in rendered


def test_textual_ast_refresh_modal_keeps_a_large_failure_report_on_screen() -> None:
    release_refresh = threading.Event()
    results: list[object] = []

    def _refresh(emit_status: Callable[..., None]) -> bool:
        emit_status("Loading Demo... (1/1)")
        emit_status("\n".join(f"  - dependency{index}" for index in range(300)))
        release_refresh.wait(timeout=10)
        return False

    async def _run() -> None:
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg({}),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )
        modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=_refresh)

        try:
            async with app_instance.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                app_instance.push_screen(modal, callback=results.append)
                for _ in range(20):
                    await pilot.pause()
                    if "dependency299" in str(modal._render_status_text()):
                        break

                dialog = modal.query_one("#ast-refresh-dialog")
                log_region = modal.query_one("#ast-refresh-log")
                assert dialog.region.height <= app_instance.size.height
                assert dialog.region.width <= app_instance.size.width
                # The oversized report scrolls inside the dialog instead of
                # pushing the dialog past the bottom of the terminal.
                assert log_region.virtual_size.height > log_region.region.height
                assert app_instance.focused is modal.query_one("#ast-refresh-close")

                # The report is reachable with the keyboard, not just clipped.
                log_region.focus()
                await pilot.pause()
                await pilot.press("pagedown")
                await pilot.pause()
                assert log_region.scroll_offset.y > 0

                await pilot.press("escape")
                for _ in range(10):
                    await pilot.pause()
                    if results:
                        break
                assert results == [None]
        finally:
            release_refresh.set()

    asyncio.run(_run())


def test_confirm_screen_without_a_note_answers_no() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        answers: list[object] = []

        async with app_instance.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app_instance.push_screen(
                app_textual_widgets_module._ConfirmScreenImpl(title="Delete run", message="Remove it?"),
                answers.append,
            )
            await pilot.pause()

            assert not list(app_instance.screen.query("#confirm-note"))

            await pilot.click("#confirm-no")
            await pilot.pause()

        assert answers == [False]

    asyncio.run(_run())


def test_confirm_screen_ignores_an_unrelated_button(monkeypatch: pytest.MonkeyPatch) -> None:
    modal = app_textual_widgets_module._ConfirmScreenImpl(title="Delete run", message="Remove it?")
    dismissed: list[object] = []
    monkeypatch.setattr(modal, "dismiss", dismissed.append)

    modal.on_button_pressed(Button.Pressed(Button("Other", id="confirm-other")))

    assert dismissed == []


def test_textual_ast_refresh_modal_ignores_a_result_after_close(monkeypatch: pytest.MonkeyPatch) -> None:
    dismissed: list[object] = []
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    monkeypatch.setattr(modal, "query_one", lambda *_args, **_kwargs: SimpleNamespace(update=lambda _text: None))
    monkeypatch.setattr(modal, "dismiss", lambda result: dismissed.append(result))

    modal.action_close()
    modal._update_status("late line")
    modal._finish_refresh(ok=False, exc=None)

    assert dismissed == [None]
    assert modal._refresh_failed is True
    assert modal._render_status_text() == "Starting parser AST cache refresh..."


def test_textual_ast_refresh_modal_records_exception_and_dismisses(monkeypatch: pytest.MonkeyPatch) -> None:
    status_updates: list[str] = []
    dismissed: list[object] = []

    modal = app_textual_widgets_module._AstRefreshModalScreen(
        refresh_fn=lambda _emit_status: (_ for _ in ()).throw(RuntimeError("boom"))
    )

    monkeypatch.setattr(
        modal,
        "query_one",
        lambda *_args, **_kwargs: SimpleNamespace(update=lambda text: status_updates.append(str(text))),
    )
    monkeypatch.setattr(modal, "dismiss", lambda result: dismissed.append(result))
    # Run the UI hop inline: this test covers the refresh failure path, and the
    # worker thread has no running app to marshal onto.
    monkeypatch.setattr(modal, "_call_on_ui", lambda callback, *args, **kwargs: callback(*args, **kwargs))

    modal._run_refresh()

    assert len(dismissed) == 1
    result = dismissed[0]
    assert getattr(result, "ok", True) is False
    assert "Parser AST cache refresh failed: boom" in getattr(result, "output", "")
    assert modal._refresh_failed is True
    assert isinstance(modal._refresh_exception, RuntimeError)


def test_textual_ast_refresh_modal_propagates_type_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    modal = app_textual_widgets_module._AstRefreshModalScreen(
        refresh_fn=lambda _emit_status: (_ for _ in ()).throw(TypeError("bad refresh wiring"))
    )

    monkeypatch.setattr(
        modal,
        "query_one",
        lambda *_args, **_kwargs: SimpleNamespace(update=lambda _text: None),
    )
    monkeypatch.setattr(modal, "dismiss", lambda _result: None)
    # Run the UI hop inline so the recorded failure reaches this assertion.
    monkeypatch.setattr(modal, "_call_on_ui", lambda callback, *args, **kwargs: callback(*args, **kwargs))

    modal._run_refresh()

    assert modal._refresh_failed is True
    assert isinstance(modal._refresh_exception, TypeError)


def test_textual_ast_refresh_modal_skips_ui_callback_without_running_app(
    caplog: pytest.LogCaptureFixture,
) -> None:
    invoked: list[str] = []
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    # A constructed but unstarted app is what the worker thread sees here:
    # dispatching onto it raises RuntimeError, exactly like a vanished app.
    modal._parent = App[object]()

    with caplog.at_level(logging.DEBUG, logger=app_textual_widgets_module.__name__):
        modal._call_on_ui(invoked.append, "ignored")

    assert invoked == []
    assert any("Skipping UI callback" in record.getMessage() for record in caplog.records)


def test_textual_open_help_popup_propagates_type_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._get_help_text_fn = lambda _cfg: (_ for _ in ()).throw(TypeError("bad help wiring"))
    shown_help: list[str] = []

    monkeypatch.setattr(app_instance, "_show_help_modal", lambda text: shown_help.append(text))

    with pytest.raises(TypeError, match="bad help wiring"):
        app_instance._open_help_popup()

    assert shown_help == []


def test_textual_show_error_modal_pushes_error_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    app_instance._show_error_modal("Unable to load target", "Target 'X' failed to load.")

    assert len(pushed) == 1
    screen, _callback = pushed[0]
    assert isinstance(screen, app_textual_widgets_module._ErrorScreen)
    assert screen._error_title == "Unable to load target"
    assert screen._error_message == "Target 'X' failed to load."


def test_textual_error_modal_renders_and_dismisses() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._show_error_modal("Failed to load target", "Target 'EveryIssueMain' failed to load.")

            await pilot.pause()

            error_dialog = query_any_screen(app_instance, "#error-dialog")
            error_title = str(query_any_screen(app_instance, "#error-dialog-title").renderable)
            error_body = str(query_any_screen(app_instance, "#error-dialog-body-text").renderable)
            assert error_title == "Failed to load target"
            assert "Target 'EveryIssueMain' failed to load." in error_body
            assert error_dialog.region.x > 0
            assert error_dialog.region.y > 0
            assert error_dialog.size.width < app_instance.size.width
            assert error_dialog.size.height < app_instance.size.height

            await pilot.press("escape")
            await pilot.pause()

            with pytest.raises((NoMatches, WrongType)):
                query_any_screen(app_instance, "#error-dialog")

    asyncio.run(_run())


def test_textual_report_error_writes_output_and_shows_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    app_instance._report_error("Save failed", "Save failed: disk full")

    assert written == ["Save failed: disk full"]
    assert len(pushed) == 1
    screen, _callback = pushed[0]
    assert isinstance(screen, app_textual_widgets_module._ErrorScreen)
    assert screen._error_title == "Save failed"
    assert screen._error_message == "Save failed: disk full"


def test_textual_save_settings_failure_shows_error_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "settings"
    messages: list[str] = []
    popups: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(str(text)))
    monkeypatch.setattr(app_instance, "_show_error_modal", lambda title, message: popups.append((title, message)))
    monkeypatch.setattr(
        "sattlint.config.save_app_settings",
        lambda _path, _cfg: (_ for _ in ()).throw(ValueError("bad config")),
    )

    app_instance.action_save_config()

    assert messages == ["Save failed: bad config"]
    assert popups == [("Save failed", "Save failed: bad config")]


def test_textual_new_project_failure_shows_error_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    messages: list[str] = []
    popups: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(str(text)))
    monkeypatch.setattr(app_instance, "_show_error_modal", lambda title, message: popups.append((title, message)))
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )
    monkeypatch.setattr(
        app_textual_actions_module,
        "_init_project",
        lambda _path: (_ for _ in ()).throw(OSError("no space")),
    )

    app_instance._new_project()

    callback = captured["callback"]
    assert callable(callback)
    callback("BrokenProject")

    assert messages == ["Failed to create configuration: no space"]
    assert popups == [("Failed to create configuration", "Failed to create configuration: no space")]


def test_textual_second_error_modal_does_not_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    pushed: list[object] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append(screen))

    app_instance._show_error_modal("First", "first failure")
    app_instance._show_error_modal("Second", "second failure")

    assert len(pushed) == 1


def test_textual_failed_ui_task_reports_instead_of_dropping(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    reported: list[tuple[str, str]] = []

    class FailingTask:
        def __init__(self) -> None:
            self._callbacks: list[Callable[[object], object]] = []

        def add_done_callback(self, callback: Callable[[object], object]) -> None:
            self._callbacks.append(callback)

        def cancelled(self) -> bool:
            return False

        def exception(self) -> BaseException | None:
            return RuntimeError("prompt wiring failed")

        def finish(self) -> None:
            for callback in tuple(self._callbacks):
                callback(self)

    task = FailingTask()
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reported.append((title, message)))

    app_textual_actions_module._track_ui_task(app_instance, cast("asyncio.Task[None]", task))
    task.finish()

    assert reported == [("Action failed", "Action failed: prompt wiring failed")]


def test_textual_dialog_close_restores_the_previous_focus() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                cast(
                    "AnalyzerSpec",
                    SimpleNamespace(key="a", name="A", description="", category="correctness"),
                )
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            analyzers = app_instance.query_one("#analyze-section-analyzers")
            analyzers.focus()
            await pilot.pause()

            app_instance.present_request(
                app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")
            )
            await pilot.pause()

            assert app_instance._active_request is not None
            app_instance._resolve_request(app_instance._active_request, True)
            # Resolution defers the callback and focus restore through the app
            # message loop, so poll until the deferred focus lands.
            for _ in range(10):
                await pilot.pause()
                if app_instance.focused is not None and app_instance.focused.id == "analyze-section-analyzers":
                    break

            assert app_instance._active_request is None
            assert app_instance.focused is not None
            assert app_instance.focused.id == "analyze-section-analyzers"

    asyncio.run(_run())


def _menu_option(key: str, label: str, description: str = "") -> app_textual_shared_module._MenuOption:
    return app_textual_shared_module._MenuOption(key=key, label=label, description=description)


def _menu_request(
    *options: app_textual_shared_module._MenuOption,
    title: str = "Choose",
    intro: str | None = None,
    note: str | None = None,
) -> app_textual_shared_module.InteractionRequest:
    return app_textual_shared_module.InteractionRequest(
        kind="menu",
        title=title,
        intro=intro,
        note=note,
        options=tuple(options),
    )


def test_require_widget_rejects_an_owner_without_a_query_surface() -> None:
    with pytest.raises(TypeError, match="widget owner cannot query children"):
        app_textual_widgets_module._require_widget(object(), "#missing")


def test_textual_interaction_menu_renders_intro_note_and_option_descriptions() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(
            _menu_option("1", "Run analysis", "uses the cached graphs"),
            _menu_option("2", "Stop"),
            title="Analyze",
            intro="Pick an action.",
            note="Enter confirms.",
        )

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            pane = app_instance._interaction_pane
            assert pane is not None
            assert str(pane.query_one("#interaction-title", _CompatStatic).renderable) == "Analyze"
            assert str(pane.query_one("#interaction-intro", _CompatStatic).renderable) == "Pick an action."
            assert str(pane.query_one("#interaction-note", _CompatStatic).renderable) == "Enter confirms."
            assert str(pane.query_one("#option-1", app_textual_widgets_module._ButtonBase).label) == (
                "1) Run analysis - uses the cached graphs"
            )
            assert str(pane.query_one("#option-2", app_textual_widgets_module._ButtonBase).label) == "2) Stop"

            await pilot.press("escape")
            await pilot.pause()
            assert request.result_future.result() is None
            assert request.cancelled is True

    asyncio.run(_run())


def test_textual_interaction_menu_typeahead_submits_a_resolved_key() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.press("2")
            await pilot.pause()

            assert request.result_future.done() is True
            assert request.result_future.result() == "2"

    asyncio.run(_run())


def test_textual_interaction_menu_typeahead_buffers_and_erases_multi_digit_keys() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("10", "First"), _menu_option("11", "Second"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None
            ledger = pane.query_one("#interaction-ledger", _CompatStatic)

            await pilot.press("1")
            await pilot.pause()

            assert "Current choice: 1" in str(ledger.renderable)
            assert request.result_future.done() is False
            assert app_instance.focused is not None
            assert app_instance.focused.id == "option-10"

            await pilot.press("backspace")
            await pilot.pause()

            assert "Current choice:" not in str(ledger.renderable)
            # A second backspace with an empty buffer is a no-op.
            await pilot.press("backspace")
            await pilot.pause()
            assert "Current choice:" not in str(ledger.renderable)

            await pilot.press("1")
            await pilot.press("1")
            await pilot.pause()

            assert request.result_future.result() == "11"

    asyncio.run(_run())


def test_textual_interaction_menu_enter_uses_the_buffered_choice() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        # "1" alone is a prefix of "10", so typing it does not resolve yet.
        request = _menu_request(_menu_option("1", "Run"), _menu_option("10", "Run all"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.press("1")
            await pilot.pause()
            assert request.result_future.done() is False

            await pilot.press("enter")
            await pilot.pause()

            assert request.result_future.result() == "1"

    asyncio.run(_run())


def test_textual_interaction_menu_enter_uses_the_focused_option() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None
            pane.query_one("#option-2", app_textual_widgets_module._ButtonBase).focus()
            await pilot.pause()
            assert pane._focused_menu_choice() == "2"

            await pilot.press("enter")
            await pilot.pause()

            assert request.result_future.result() == "2"

    asyncio.run(_run())


def test_textual_interaction_menu_enter_without_focus_keeps_the_request_open() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            app_instance.set_focus(None)
            await pilot.pause()
            assert app_instance.focused is None
            assert pane._focused_menu_choice() is None

            pane._submit_current_request()
            await pilot.pause()

            assert request.result_future.done() is False
            assert app_instance._active_request is request

            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(_run())


def test_textual_interaction_focus_helpers_track_the_focused_control() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            first_focus = app_instance.focused
            pane.action_focus_next_control()
            await pilot.pause()
            assert app_instance.focused is not first_focus
            pane.action_focus_previous_control()
            await pilot.pause()
            assert app_instance.focused is first_focus

            # A prefix that matches no option, and an empty prefix, leave focus alone.
            pane._focus_matching_option("")
            assert app_instance.focused is first_focus
            pane._focus_matching_option("z")
            assert app_instance.focused is first_focus

            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(_run())


def test_textual_interaction_focused_menu_choice_reports_only_option_buttons() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(
            kind="notice",
            message="Something happened.",
        )

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            app_instance.query_one("#continue", app_textual_widgets_module._ButtonBase).focus()
            await pilot.pause()
            assert pane._focused_menu_choice() is None

            app_instance.set_focus(None)
            await pilot.pause()
            assert pane._focused_menu_choice() is None

            app_instance.query_one("#continue", app_textual_widgets_module._ButtonBase).focus()
            await pilot.press("enter")
            await pilot.pause()

            assert request.result_future.result() is None
            assert request.cancelled is False

    asyncio.run(_run())


def test_textual_interaction_menu_option_button_submits_its_key() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.click("#option-2")
            await pilot.pause()

            assert request.result_future.result() == "2"

    asyncio.run(_run())


def test_textual_interaction_prompt_submits_typed_text() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            input_widget = app_instance.query_one("#interaction-input", app_textual_widgets_module._InputBase)
            input_widget.value = "Alpha"
            await pilot.press("enter")
            await pilot.pause()

            assert request.result_future.result() == "Alpha"

    asyncio.run(_run())


def test_textual_interaction_prompt_cancel_button_returns_the_default() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="keep")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.click("#cancel")
            await pilot.pause()

            assert request.result_future.result() == "keep"
            assert request.cancelled is False

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("pressed", "expected"),
    [
        ("y", True),
        ("Y", True),
        ("n", False),
        ("N", False),
    ],
)
def test_textual_interaction_confirm_answers_from_the_keyboard(pressed: str, expected: bool) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.press(pressed)
            await pilot.pause()

            assert request.result_future.result() is expected

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("button_id", "expected"),
    [("#yes", True), ("#no", False)],
)
def test_textual_interaction_confirm_buttons_answer(button_id: str, expected: bool) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.click(button_id)
            await pilot.pause()

            assert request.result_future.result() is expected

    asyncio.run(_run())


@pytest.mark.parametrize(("key", "cancelled"), [("enter", False), ("escape", True)])
def test_textual_interaction_notice_continues_and_cancels(key: str, cancelled: bool) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="notice", message="Something happened.")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            assert app_instance.query_one("#continue", app_textual_widgets_module._ButtonBase) is not None
            await pilot.press(key)
            await pilot.pause()

            assert request.result_future.result() is None
            assert request.cancelled is cancelled

    asyncio.run(_run())


def test_textual_interaction_menu_escape_without_back_option_cancels() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.press("escape")
            await pilot.pause()

            assert request.result_future.result() is None
            assert request.cancelled is True

    asyncio.run(_run())


def test_textual_interaction_erase_choice_respects_non_menu_requests() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            pane._focus_matching_option("z")
            pane.action_erase_choice()
            await pilot.pause()

            assert pane._choice_buffer == ""
            assert app_instance.query_one("#interaction-input", app_textual_widgets_module._InputBase).value == ""
            assert request.result_future.done() is False

            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(_run())


def test_textual_help_screen_ignores_other_button_ids() -> None:
    results: list[object] = []
    screen = app_textual_widgets_module._HelpScreen(help_text="Guide")
    screen.dismiss = lambda result: results.append(result)  # type: ignore[method-assign]

    screen.on_button_pressed(
        app_textual_widgets_module._ButtonBase.Pressed(app_textual_widgets_module._ButtonBase(id="other"))
    )

    assert results == []


def test_textual_error_screen_ignores_other_button_ids() -> None:
    results: list[object] = []
    screen = app_textual_widgets_module._ErrorScreen(title="Broken", message="Details")
    screen.dismiss = lambda result: results.append(result)  # type: ignore[method-assign]

    screen.on_button_pressed(
        app_textual_widgets_module._ButtonBase.Pressed(app_textual_widgets_module._ButtonBase(id="other"))
    )

    assert results == []


def test_textual_interaction_submit_action_uses_the_buffered_menu_choice() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("10", "Run all"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            pane._choice_buffer = "1"
            pane.action_submit_or_activate()
            await pilot.pause()

            assert request.result_future.result() == "1"

    asyncio.run(_run())


def test_textual_interaction_submit_action_uses_the_focused_menu_choice() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"), _menu_option("2", "Stop"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None
            pane.query_one("#option-2", app_textual_widgets_module._ButtonBase).focus()
            await pilot.pause()

            pane.action_submit_or_activate()
            await pilot.pause()

            assert request.result_future.result() == "2"

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("focused_id", "expected"),
    [("yes", True), ("no", False)],
)
def test_textual_interaction_submit_action_reads_the_focused_confirm_button(focused_id: str, expected: bool) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None
            pane.query_one(f"#{focused_id}", app_textual_widgets_module._ButtonBase).focus()
            await pilot.pause()

            pane.action_submit_or_activate()
            await pilot.pause()

            assert request.result_future.result() is expected

    asyncio.run(_run())


def test_textual_interaction_submit_action_reads_the_prompt_input() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None
            pane.query_one("#interaction-input", app_textual_widgets_module._InputBase).value = "Beta"

            pane.action_submit_or_activate()
            await pilot.pause()

            assert request.result_future.result() == "Beta"

    asyncio.run(_run())


def test_textual_interaction_submit_action_continues_a_notice() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="notice", message="Something happened.")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            pane.action_submit_or_activate()
            await pilot.pause()

            assert request.result_future.result() is None
            assert request.cancelled is False

    asyncio.run(_run())


def test_textual_interaction_confirm_escape_cancels_with_false() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()

            await pilot.press("escape")
            await pilot.pause()

            assert request.result_future.result() is False
            assert request.cancelled is True

    asyncio.run(_run())


def test_textual_interaction_prompt_submit_button_returns_the_typed_text() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            app_instance.query_one("#interaction-input", app_textual_widgets_module._InputBase).value = "Gamma"

            await pilot.click("#submit")
            await pilot.pause()

            assert request.result_future.result() == "Gamma"

    asyncio.run(_run())


def test_textual_interaction_input_submission_ignores_non_prompt_requests() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = _menu_request(_menu_option("1", "Run"))

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            pane.on_input_submitted(Input.Submitted(Input(""), "ignored"))
            await pilot.pause()

            assert request.result_future.done() is False
            assert request.response is None

            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(_run())


def test_textual_help_screen_close_button_and_escape_dismiss_it() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            button_results: list[object] = []
            app_instance.push_screen(
                app_textual_widgets_module._HelpScreen(help_text="Guide body"),
                callback=button_results.append,
            )
            await pilot.pause()
            assert (
                str(app_instance.screen.query_one("#help-dialog-body-text", _CompatStatic).renderable) == "Guide body"
            )

            await pilot.click("#help-dialog-close")
            await pilot.pause()
            assert button_results == [None]

            escape_results: list[object] = []
            app_instance.push_screen(
                app_textual_widgets_module._HelpScreen(help_text="Guide body"),
                callback=escape_results.append,
            )
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert escape_results == [None]

    asyncio.run(_run())


def test_textual_error_screen_close_button_dismisses_it() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            results: list[object] = []
            app_instance.push_screen(
                app_textual_widgets_module._ErrorScreen(title="Broken", message="Details"),
                callback=results.append,
            )
            await pilot.pause()

            await pilot.click("#error-dialog-close")
            await pilot.pause()

            assert results == [None]

    asyncio.run(_run())


def test_textual_number_prompt_cancel_button_and_enter_dismiss_it() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            cancel_results: list[object] = []
            cancel_screen = app_textual_widgets_module._NumberPromptScreen(
                title="Set limit", message="Enter MB", default="32"
            )
            app_instance.push_screen(cancel_screen, callback=cancel_results.append)
            await pilot.pause()

            cancel_screen.on_button_pressed(
                app_textual_widgets_module._ButtonBase.Pressed(
                    app_textual_widgets_module._ButtonBase("", id="number-prompt-other")
                )
            )
            await pilot.pause()
            assert cancel_results == []

            await pilot.click("#number-prompt-cancel")
            await pilot.pause()

            assert cancel_results == [None]

            submit_results: list[object] = []
            submit_screen = app_textual_widgets_module._NumberPromptScreen(
                title="Set limit", message="Enter MB", default="32"
            )
            app_instance.push_screen(submit_screen, callback=submit_results.append)
            await pilot.pause()

            submit_screen.query_one("#number-prompt-input", app_textual_widgets_module._InputBase).value = "64"
            await pilot.press("enter")
            await pilot.pause()

            assert submit_results == ["64"]

    asyncio.run(_run())


def test_textual_filtered_directory_tree_applies_suffix_filters(tmp_path: Path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    keep = tmp_path / "keep.s"
    keep.write_text("", encoding="utf-8")
    drop = tmp_path / "drop.x"
    drop.write_text("", encoding="utf-8")
    paths = [folder, keep, drop]

    class _TreeHost(App[object]):
        def compose(self) -> ComposeResult:
            yield app_textual_widgets_module._FilteredDirectoryTree(str(tmp_path), id="no-filter")
            yield app_textual_widgets_module._FilteredDirectoryTree(str(tmp_path), file_suffix=".S", id="single")
            yield app_textual_widgets_module._FilteredDirectoryTree(
                str(tmp_path), file_suffixes=[".S", ".X"], id="multiple"
            )

    async def _run() -> None:
        async with _TreeHost().run_test() as pilot:
            await pilot.pause()
            assert (
                list(
                    pilot.app.query_one("#no-filter", app_textual_widgets_module._FilteredDirectoryTree).filter_paths(
                        paths
                    )
                )
                == paths
            )
            assert list(
                pilot.app.query_one("#single", app_textual_widgets_module._FilteredDirectoryTree).filter_paths(paths)
            ) == [folder, keep]
            assert (
                list(
                    pilot.app.query_one("#multiple", app_textual_widgets_module._FilteredDirectoryTree).filter_paths(
                        paths
                    )
                )
                == paths
            )

    asyncio.run(_run())


def test_textual_file_browser_multiple_start_paths_render_buttons(tmp_path: Path) -> None:
    first = tmp_path / "alpha"
    first.mkdir()
    second = tmp_path / "beta"
    second.mkdir()

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[first, second])
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()
            await pilot.pause()

            assert (
                str(screen.query_one("#file-browser-title", _CompatStatic).renderable) == "Select Target File or Folder"
            )
            assert str(screen.query_one("#file-browser-dir-0", app_textual_widgets_module._ButtonBase).label) == "alpha"
            assert str(screen.query_one("#file-browser-dir-1", app_textual_widgets_module._ButtonBase).label) == "beta"

            await pilot.click("#file-browser-cancel")
            await pilot.pause()

            assert results == [None]

    asyncio.run(_run())


def test_textual_file_browser_directory_button_switches_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "alpha"
    first.mkdir()
    second = tmp_path / "beta"
    second.mkdir()
    screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[first, second])
    tree = SimpleNamespace(path=str(first))
    select_button = SimpleNamespace(disabled=False)
    widgets: dict[str, object] = {
        "#file-browser-tree": tree,
        "#file-browser-selection": SimpleNamespace(update=lambda _text: None),
        "#file-browser-select": select_button,
    }
    monkeypatch.setattr(
        app_textual_widgets_module,
        "_query_required",
        lambda _owner, selector, _expected_type=None: widgets[selector],
    )

    screen.on_button_pressed(_pressed("file-browser-dir-1"))

    assert tree.path == second
    assert screen._current_path is None
    assert select_button.disabled is True


def test_textual_file_browser_candidate_list_selects_and_dismisses_a_name(tmp_path: Path) -> None:
    demo = (tmp_path / "Demo.s", tmp_path / "Demo.x")
    other = (tmp_path / "Other.s",)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", tuple(str(path) for path in demo)), ("Other", tuple(str(path) for path in other))),
        )
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            assert screen.query_one("#file-browser-intro") is not None
            assert screen.query_one("#file-browser-browse-filesystem") is not None
            list_view = screen.query_one("#file-browser-targets", app_textual_widgets_module._ListViewBase)
            assert list_view.index == 0
            assert screen._candidate_name == "Demo"
            assert "Highlighted: Demo" in str(screen.query_one("#file-browser-selection", _CompatStatic).renderable)
            assert screen.query_one("#file-browser-select", app_textual_widgets_module._ButtonBase).disabled is False

            list_view.action_cursor_down()
            await pilot.pause()

            assert list_view.index == 1
            assert screen._candidate_name == "Other"
            assert "Highlighted: Other" in str(screen.query_one("#file-browser-selection", _CompatStatic).renderable)

            await pilot.click("#file-browser-select")
            await pilot.pause()

            assert results == ["Other"]

    asyncio.run(_run())


def test_textual_file_browser_candidate_list_browses_the_filesystem(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", (str(tmp_path / "Demo.s"),)),),
        )

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            await pilot.click("#file-browser-browse-filesystem")
            await pilot.pause()

            assert screen._show_candidate_list is False
            assert app_instance.screen is not screen
            assert app_instance.screen.query_one("#file-browser-tree") is not None

    asyncio.run(_run())


def test_textual_file_browser_candidate_list_without_a_highlight_does_not_select(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", (str(tmp_path / "Demo.s"),)),),
        )
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            screen._set_candidate_selection(None)
            assert str(screen.query_one("#file-browser-selection", _CompatStatic).renderable) == "Highlighted: (none)"
            assert screen.query_one("#file-browser-select", app_textual_widgets_module._ButtonBase).disabled is True
            assert screen._candidate_summary(99) == "Highlighted: (none)"

            await pilot.click("#file-browser-select")
            await pilot.pause()

            assert results == []
            assert app_instance.screen is screen

    asyncio.run(_run())


def test_textual_file_browser_list_events_ignore_other_lists(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", (str(tmp_path / "Demo.s"),)),),
        )
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()
            screen.on_list_view_highlighted(
                cast(
                    app_textual_widgets_module._ListViewBase.Highlighted,
                    SimpleNamespace(list_view=SimpleNamespace(id="other", index=1)),
                )
            )
            screen.on_list_view_selected(
                cast(
                    app_textual_widgets_module._ListViewBase.Selected,
                    SimpleNamespace(list_view=SimpleNamespace(id="other", index=0)),
                )
            )
            screen.on_list_view_selected(
                cast(
                    app_textual_widgets_module._ListViewBase.Selected,
                    SimpleNamespace(list_view=SimpleNamespace(id="file-browser-targets", index=7)),
                )
            )
            screen.on_list_view_selected(
                cast(
                    app_textual_widgets_module._ListViewBase.Selected,
                    SimpleNamespace(list_view=SimpleNamespace(id="file-browser-targets", index=None)),
                )
            )
            await pilot.pause()

            assert screen._candidate_name == "Demo"
            assert results == []

    asyncio.run(_run())


def test_textual_file_browser_tree_mode_ignores_candidate_list_events(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[tmp_path])
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()

            screen.on_list_view_highlighted(
                cast(app_textual_widgets_module._ListViewBase.Highlighted, SimpleNamespace(list_view=None))
            )
            screen.on_list_view_selected(
                cast(app_textual_widgets_module._ListViewBase.Selected, SimpleNamespace(list_view=None))
            )
            await pilot.pause()

            assert results == []

            await pilot.press("escape")
            await pilot.pause()
            assert results == [None]

    asyncio.run(_run())


def test_textual_file_browser_plain_file_selection_uses_the_select_label(tmp_path: Path) -> None:
    file_path = tmp_path / "Program.s"
    file_path.write_text("", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[tmp_path])

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            tree = screen.query_one("#file-browser-tree", app_textual_widgets_module._DirectoryTreeBase)

            screen._update_selection(file_path)
            await pilot.pause()

            select_button = screen.query_one("#file-browser-select", app_textual_widgets_module._ButtonBase)
            assert select_button.label == "Select"
            assert select_button.disabled is False
            assert screen._current_path == file_path

            # Navigation helpers only apply to directory-only browsers.
            screen._refresh_up_button(file_path)
            screen._navigate_up()
            assert Path(tree.path) == tmp_path
            assert screen._current_path == file_path

    asyncio.run(_run())


def test_textual_project_picker_without_projects_disables_open_and_delete(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            assert screen.query_one("#project-picker-open", app_textual_widgets_module._ButtonBase).disabled is True
            assert screen.query_one("#project-picker-delete", app_textual_widgets_module._ButtonBase).disabled is True
            assert screen._selected_path is None

            # A missing selection stays missing when there is nothing to select.
            list_view = screen.query_one("#project-picker-list", app_textual_widgets_module._ListViewBase)
            screen.on_list_view_highlighted(app_textual_widgets_module._ListViewBase.Highlighted(list_view, None))
            screen._select_first_project()
            assert screen._selected_path is None

    asyncio.run(_run())


def test_textual_project_picker_opens_the_highlighted_project(tmp_path: Path) -> None:
    for name in ("Alpha", "Beta"):
        (tmp_path / f"{name}.slproj").write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            list_view = screen.query_one("#project-picker-list", app_textual_widgets_module._ListViewBase)
            list_view.action_cursor_down()
            await pilot.pause()
            assert screen._selected_path == tmp_path / "Beta.slproj"

            await pilot.click("#project-picker-open")
            await pilot.pause()

            assert results == [tmp_path / "Beta.slproj"]

    asyncio.run(_run())


def test_textual_project_picker_delete_and_cancel_report_their_actions(tmp_path: Path) -> None:
    (tmp_path / "Alpha.slproj").write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            delete_results: list[object] = []
            delete_screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
            app_instance.push_screen(delete_screen, callback=delete_results.append)
            await pilot.pause()
            await pilot.pause()

            await pilot.click("#project-picker-delete")
            await pilot.pause()
            assert delete_results == [("delete", tmp_path / "Alpha.slproj")]

            cancel_results: list[object] = []
            cancel_screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
            app_instance.push_screen(cancel_screen, callback=cancel_results.append)
            await pilot.pause()
            await pilot.pause()

            await pilot.click("#project-picker-cancel")
            await pilot.pause()
            assert cancel_results == [None]

            escape_results: list[object] = []
            escape_screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
            app_instance.push_screen(escape_screen, callback=escape_results.append)
            await pilot.pause()
            await pilot.pause()

            await pilot.press("escape")
            await pilot.pause()
            assert escape_results == [None]

    asyncio.run(_run())


def test_textual_project_picker_highlight_reset_restores_the_first_row(tmp_path: Path) -> None:
    for name in ("Alpha", "Beta"):
        (tmp_path / f"{name}.slproj").write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            list_view = screen.query_one("#project-picker-list", app_textual_widgets_module._ListViewBase)

            list_view.index = None
            await pilot.pause()

            assert list_view.index == 0
            assert screen._selected_path == tmp_path / "Alpha.slproj"
            assert screen.query_one("#project-picker-open", app_textual_widgets_module._ButtonBase).disabled is False

    asyncio.run(_run())


def test_textual_project_picker_highlight_ignores_other_lists(tmp_path: Path) -> None:
    (tmp_path / "Alpha.slproj").write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            screen.on_list_view_highlighted(
                cast(
                    app_textual_widgets_module._ListViewBase.Highlighted,
                    SimpleNamespace(list_view=SimpleNamespace(id="other", index=0)),
                )
            )
            await pilot.pause()

            assert screen._selected_path == tmp_path / "Alpha.slproj"

    asyncio.run(_run())


def test_textual_ast_refresh_close_button_can_be_used_twice() -> None:
    release_refresh = threading.Event()

    def _refresh(_emit_status: Callable[..., None]) -> bool:
        release_refresh.wait(timeout=10)
        return True

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=_refresh)
        results: list[object] = []

        try:
            async with app_instance.run_test() as pilot:
                app_instance.push_screen(modal, callback=results.append)
                await pilot.pause()

                await pilot.click("#ast-refresh-close")
                await pilot.pause()
                assert results == [None]
                assert modal._dismissed is True

                modal.action_close()
                await pilot.pause()
                assert results == [None]

                release_refresh.set()
                await pilot.pause()
                assert results == [None]
        finally:
            release_refresh.set()

    asyncio.run(_run())


def test_textual_ast_refresh_status_handles_loading_and_blank_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    updates: dict[str, str] = {}

    def _fake_query(selector: str, *_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(update=lambda text: updates.__setitem__(selector, str(text)))

    monkeypatch.setattr(modal, "query_one", _fake_query)

    modal._update_status("")
    assert updates == {}

    modal._update_status("Loading target Alpha")
    assert modal._activity_line == "Loading target Alpha"
    assert updates["#ast-refresh-activity"] == "Loading target Alpha"

    modal._update_status("first line\n\nsecond line")
    assert modal._status_lines[-3:] == ["first line", "", "second line"]
    assert modal._activity_line is None
    assert updates["#ast-refresh-activity"] == ""
    assert updates["#ast-refresh-status"] == modal._render_status_text()


def test_textual_ast_refresh_emit_status_ignores_empty_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    updates: dict[str, str] = {}

    def _fake_query(selector: str, *_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(update=lambda text: updates.__setitem__(selector, str(text)))

    monkeypatch.setattr(modal, "query_one", _fake_query)
    monkeypatch.setattr(modal, "_call_on_ui", lambda callback, *args, **kwargs: callback(*args, **kwargs))

    modal._emit_status()
    modal._emit_status(None, "   ")
    assert modal._status_lines == ["Starting parser AST cache refresh..."]
    assert updates == {}

    modal._emit_status("Loaded", "  target Alpha \n")
    assert modal._status_lines[-1] == "Loaded target Alpha"
    assert "#ast-refresh-status" in updates


def _pressed(button_id: str) -> app_textual_widgets_module._ButtonBase.Pressed:
    return app_textual_widgets_module._ButtonBase.Pressed(app_textual_widgets_module._ButtonBase(id=button_id))


def test_textual_file_browser_candidate_list_enter_dismisses_the_highlighted_name(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", (str(tmp_path / "Demo.s"),)), ("Other", (str(tmp_path / "Other.s"),))),
        )
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            list_view = screen.query_one("#file-browser-targets", app_textual_widgets_module._ListViewBase)
            list_view.action_cursor_down()
            list_view.focus()
            await pilot.pause()

            await pilot.press("enter")
            await pilot.pause()

            assert results == ["Other"]

    asyncio.run(_run())


def test_textual_file_browser_select_button_without_a_candidate_does_nothing(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(
            start_paths=[tmp_path],
            candidates=(("Demo", (str(tmp_path / "Demo.s"),)),),
        )
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            screen._candidate_name = None
            screen.on_button_pressed(_pressed("file-browser-select"))
            await pilot.pause()

            assert results == []
            assert app_instance.screen is screen

    asyncio.run(_run())


def test_textual_file_browser_ignores_unknown_button_ids(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[tmp_path])
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()

            screen.on_button_pressed(_pressed("file-browser-unknown"))
            screen._current_path = None
            screen.on_button_pressed(_pressed("file-browser-select"))
            await pilot.pause()

            assert results == []
            assert app_instance.screen is screen

    asyncio.run(_run())


def test_textual_file_browser_tree_highlight_without_data_keeps_the_selection(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[tmp_path])

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()

            screen._current_path = None
            screen.on_tree_node_highlighted(
                cast(
                    app_textual_widgets_module._TreeBase.NodeHighlighted[_DirEntry],
                    SimpleNamespace(node=SimpleNamespace(data=None)),
                )
            )
            await pilot.pause()

            assert screen._current_path is None

    asyncio.run(_run())


def test_textual_file_browser_candidate_list_can_mount_without_candidates(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._FileBrowserScreen(start_paths=[tmp_path])
        # The candidate view is normally only mounted with candidates; the
        # mount path still has to disable Select when the list is empty.
        screen._show_candidate_list = True

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            list_view = screen.query_one("#file-browser-targets", app_textual_widgets_module._ListViewBase)
            assert len(list_view.children) == 0
            assert screen.query_one("#file-browser-select", app_textual_widgets_module._ButtonBase).disabled is True
            assert screen._candidate_name is None

    asyncio.run(_run())


def test_textual_interaction_prompt_ignores_an_unknown_button() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Name?", default="")

        async with app_instance.run_test() as pilot:
            app_instance.present_request(request)
            await pilot.pause()
            pane = app_instance._interaction_pane
            assert pane is not None

            pane.on_button_pressed(_pressed("unrelated"))
            await pilot.pause()

            # An unknown control falls through to the generic continue response.
            assert request.result_future.result() is None
            assert request.cancelled is False

    asyncio.run(_run())


def test_textual_project_picker_first_selection_handles_an_empty_list_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
    first_project = tmp_path / "Alpha.slproj"
    screen._project_paths = [first_project]

    class _FakeWidget:
        children: ClassVar[list[object]] = []
        disabled = False

        def update(self, _text: object) -> None:
            return None

    def _fake_query(_owner: object, _selector: str, _expected_type: object = None) -> object:
        return _FakeWidget()

    monkeypatch.setattr(app_textual_widgets_module, "_query_required", _fake_query)

    screen._select_first_project()

    assert screen._selected_path == first_project


def test_textual_project_picker_ignores_actions_without_a_selection(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)
        results: list[object] = []

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen, callback=results.append)
            await pilot.pause()
            await pilot.pause()

            screen._selected_path = None
            screen.on_button_pressed(_pressed("project-picker-open"))
            screen.on_button_pressed(_pressed("project-picker-delete"))
            screen.on_button_pressed(_pressed("project-picker-unknown"))
            await pilot.pause()

            assert results == []
            assert app_instance.screen is screen

    asyncio.run(_run())


def test_textual_ast_refresh_ignores_other_button_ids() -> None:
    modal = app_textual_widgets_module._AstRefreshModalScreen(refresh_fn=lambda _emit_status: True)
    dismissed: list[object] = []
    modal.dismiss = lambda result: dismissed.append(result)  # type: ignore[method-assign]

    modal.on_button_pressed(_pressed("ast-refresh-other"))

    assert dismissed == []


def test_the_supported_textual_range_matches_the_declared_dependency() -> None:
    """The import guard's message must not drift from the declared pin."""
    with (Path(__file__).resolve().parents[2] / "pyproject.toml").open("rb") as handle:
        dependencies = tomllib.load(handle)["project"]["dependencies"]

    declared = next(dependency for dependency in dependencies if dependency.startswith("textual"))
    assert declared == app_textual_widgets_module._TEXTUAL_SUPPORTED_RANGE


def test_textual_project_picker_degrades_when_the_directory_is_unreadable(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path / "missing")

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            assert screen._selected_path is None
            assert screen.query_one("#project-picker-open", app_textual_widgets_module._ButtonBase).disabled is True

    asyncio.run(_run())


def test_saved_configuration_listing_reuses_one_directory_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    first = projects_dir / "One.slproj"
    first.write_text("", encoding="utf-8")
    app_textual_widgets_module._SAVED_CONFIGURATION_CACHE.clear()
    scans: list[Path] = []
    real_iterdir = Path.iterdir

    def counting_iterdir(self: Path):
        scans.append(self)
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)

    assert app_textual_widgets_module._saved_configuration_paths(projects_dir) == (first,)
    assert app_textual_widgets_module._saved_configuration_paths(projects_dir) == (first,)
    assert scans == [projects_dir]

    second = projects_dir / "Two.slproj"
    second.write_text("", encoding="utf-8")
    assert app_textual_widgets_module._saved_configuration_paths(projects_dir) == (first, second)
    assert scans == [projects_dir, projects_dir]


def test_saved_configuration_listing_without_directory_metadata_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    first = projects_dir / "One.slproj"
    first.write_text("", encoding="utf-8")
    app_textual_widgets_module._SAVED_CONFIGURATION_CACHE.clear()
    monkeypatch.setattr(app_textual_widgets_module, "_saved_configuration_directory_key", lambda _path: None)

    assert app_textual_widgets_module._saved_configuration_paths(projects_dir) == (first,)
    second = projects_dir / "Two.slproj"
    second.write_text("", encoding="utf-8")

    assert app_textual_widgets_module._saved_configuration_paths(projects_dir) == (first, second)
    assert app_textual_widgets_module._SAVED_CONFIGURATION_CACHE == {}
