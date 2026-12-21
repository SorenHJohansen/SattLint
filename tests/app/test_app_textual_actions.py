# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Managed actions, view activation, and session output retention.

These tests drive the shell's internal action handlers and retention state
directly, so its private members are part of the surface under test.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from rich.rule import Rule
from rich.text import Text
from textual.css.query import NoMatches
from textual.events import Click
from textual.widgets import Button, ListItem, ListView

from sattlint import ui as app_textual
from sattlint.application.cancellation import AnalysisCancellation
from sattlint.config.string_capacities import standard_string_capacities_dict
from sattlint.project import DEFAULT_PROJECT_DICT, SattLintProjectFile, init_project, load_project
from sattlint.runs import RunRecord, RunSummary, RunTargetRecord
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_results as app_textual_results_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
from sattlint.ui import _app_textual_widgets as app_textual_widgets_module
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    typed_cfg,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_start_action_starts_a_daemon_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    created_threads: list[object] = []

    class FakeThread(threading.Thread):
        def start(self) -> None:
            return None

    class FakeTextualApp(app_textual.SattLintTextualApp):
        def _start_action_thread(self, work: Callable[[], None], *, label: str, action_id: str) -> threading.Thread:
            assert label == "Run selected analyses"
            assert action_id == "action-analyze"
            thread = FakeThread()
            created_threads.append(thread)
            return thread

    app_instance = FakeTextualApp(
        cfg=typed_cfg({"analyzed_programs_and_libraries": ["TargetA"]}),
        summarize_targets_fn=lambda _cfg: "targets",
        get_help_text_fn=lambda _cfg: "Help text",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
        analysis_handlers={},
    )

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(
        app_instance, "_set_active_action", lambda action_id: setattr(app_instance, "_active_job_action_id", action_id)
    )
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)

    app_instance._start_action("Run selected analyses", lambda: None, action_id="action-analyze")

    assert len(created_threads) == 1
    assert app_instance._busy is True
    assert app_instance._active_cancellation is None


def test_textual_schedule_ui_coroutine_tracks_pending_task(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeTask:
        def __init__(self) -> None:
            self._callbacks: list[Callable[[object], object]] = []

        def add_done_callback(self, callback: Callable[[object], object]) -> None:
            self._callbacks.append(callback)

        def cancelled(self) -> bool:
            return False

        def exception(self) -> BaseException | None:
            return None

        def finish(self) -> None:
            for callback in tuple(self._callbacks):
                callback(self)

    class FakeLoop:
        def __init__(self, task: FakeTask) -> None:
            self.task = task
            self.created: list[object] = []

        def create_task(self, coroutine: object) -> FakeTask:
            self.created.append(coroutine)
            return self.task

    fake_task = FakeTask()
    fake_loop = FakeLoop(fake_task)
    app_instance = make_textual_app()

    monkeypatch.setattr(asyncio, "get_running_loop", lambda: fake_loop)

    app_instance._schedule_ui_coroutine(cast("Callable[[], Coroutine[object, object, None]]", lambda: "scheduled work"))

    assert fake_loop.created == ["scheduled work"]
    assert app_instance._pending_ui_tasks is not None
    assert len(app_instance._pending_ui_tasks) == 1
    assert next(iter(app_instance._pending_ui_tasks)) is fake_task

    fake_task.finish()

    assert app_instance._pending_ui_tasks == set()


def test_textual_start_action_reports_type_errors_from_action(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeTextualApp(app_textual.SattLintTextualApp):
        def _start_action_thread(self, work: Callable[[], None], *, label: str, action_id: str) -> threading.Thread:
            assert label == "Run selected analyses"
            assert action_id == "action-analyze"
            work()
            return threading.Thread(target=lambda: None)

    app_instance = FakeTextualApp(
        cfg=typed_cfg({"analyzed_programs_and_libraries": ["TargetA"]}),
        summarize_targets_fn=lambda _cfg: "targets",
        get_help_text_fn=lambda _cfg: "Help text",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
        analysis_handlers={},
    )

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(
        app_instance, "_set_active_action", lambda action_id: setattr(app_instance, "_active_job_action_id", action_id)
    )
    emitted: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: emitted.append(str(text)))
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    popups: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_show_error_modal", lambda title, message: popups.append((title, message)))
    monkeypatch.setattr(app_instance, "call_from_thread", lambda callback, *args, **kwargs: callback(*args, **kwargs))

    app_instance._start_action(
        "Run selected analyses",
        lambda: (_ for _ in ()).throw(TypeError("bad action wiring")),
        action_id="action-analyze",
    )

    assert app_instance._busy is False
    assert emitted == [
        "Starting Run selected analyses... Live output is shown in the Run log.",
        "Run selected analyses failed: bad action wiring",
    ]
    assert popups == [("Run selected analyses failed", "Run selected analyses failed: bad action wiring")]
    assert app_instance._status_message == "Run selected analyses failed after 0:00."
    assert app_instance._status_message_level == "error"


def test_textual_activate_view_leaves_dirty_setup_changes_unsaved(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "setup"
    app_instance._dirty = True
    started: list[str] = []

    monkeypatch.setattr(app_instance, "_start_action", lambda *args, **kwargs: started.append("save"))
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)

    app_instance._activate_view("settings")

    assert started == []
    assert app_instance._active_view == "settings"
    assert app_instance._dirty is True


def test_textual_finish_action_clears_dirty_after_success() -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    app_instance._dirty = True
    app_instance._set_active_action = lambda _action_id: None  # type: ignore[method-assign]
    app_instance._refresh_summary = lambda: None  # type: ignore[method-assign]

    app_instance._finish_action(clear_dirty_on_success=True)

    assert app_instance._dirty is False


def test_textual_quit_action_leaves_while_an_action_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    exited: list[str] = []
    app_instance._busy = True

    monkeypatch.setattr(app_instance, "exit", lambda: exited.append("exit"))

    app_instance._handle_toolbar_action("action-quit")

    assert exited == ["exit"]
    assert app_instance._quitting is True


def test_textual_quit_action_forces_cancellation_before_exiting(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    cancelled: list[dict[str, object]] = []
    exited: list[str] = []
    app_instance._busy = True
    monkeypatch.setattr(
        app_instance, "_active_cancellation", SimpleNamespace(cancel=lambda **kwargs: cancelled.append(kwargs))
    )

    monkeypatch.setattr(app_instance, "exit", lambda: exited.append("exit"))

    app_instance._handle_toolbar_action("action-quit")

    assert cancelled == [{"force": True}]
    assert exited == ["exit"]


def test_textual_call_on_ui_drops_callbacks_after_quitting(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._quitting = True
    called: list[str] = []

    monkeypatch.setattr(app_instance, "call_from_thread", lambda *_args, **_kwargs: called.append("called"))

    app_instance._call_on_ui(lambda: None)

    assert called == []


def test_textual_call_on_ui_ignores_a_stopped_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    attempted: list[str] = []

    def _raise(*_args: object, **_kwargs: object) -> None:
        attempted.append("call_from_thread")
        raise RuntimeError("App is not running")

    monkeypatch.setattr(app_instance, "call_from_thread", _raise)

    # The worker must keep unwinding instead of propagating the shutdown error.
    app_instance._call_on_ui(lambda: None)

    # The marshal was attempted once and its shutdown error was swallowed.
    assert attempted == ["call_from_thread"]


def test_textual_action_thread_is_a_daemon_the_app_never_joins() -> None:
    app_instance = make_textual_app()
    release = threading.Event()

    def _wait_for_release() -> None:
        release.wait(5)

    thread = app_instance._start_action_thread(
        _wait_for_release,
        label="Run selected analyzers",
        action_id="action-analyze",
    )

    assert thread.daemon is True
    release.set()
    thread.join(2)
    assert not thread.is_alive()


def test_textual_action_thread_streams_output_to_the_ui() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        done = threading.Event()

        def work() -> None:
            app_instance._emit_output_from_thread("streamed from the action thread")
            done.set()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._start_action("Streaming action", work, action_id="action-change-review")
            assert await asyncio.to_thread(done.wait, 5)
            await pilot.pause()
            output_text = str(getattr(app_instance.query_one("#output"), "text", ""))
            assert "streamed from the action thread" in output_text

    asyncio.run(_run())


def test_textual_action_quit_routes_through_the_cancelling_quit(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    calls: list[str] = []

    monkeypatch.setattr(app_instance, "_request_quit_shell", lambda: calls.append("quit"))

    app_instance.action_quit()

    assert calls == ["quit"]


def test_textual_ctrl_q_uses_the_cancelling_quit() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        calls: list[str] = []
        app_instance._request_quit_shell = lambda: calls.append("quit")  # type: ignore[method-assign]

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+q")
            await pilot.pause()

        assert calls == ["quit"]

    asyncio.run(_run())


def test_textual_quit_does_not_wait_for_a_running_action() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        started = threading.Event()
        release = threading.Event()

        def work(_cancellation: object) -> None:
            started.set()
            release.wait(30)

        began = 0.0
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._start_action(
                "Blocking action",
                work,
                action_id="action-analyze",
                cancellable=True,
            )
            assert await asyncio.to_thread(started.wait, 5)
            began = time.monotonic()
            app_instance.action_quit()

        release.set()
        assert time.monotonic() - began < 5

    asyncio.run(_run())


def test_textual_write_output_preserves_blank_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    written: list[object] = []
    scrolled: list[bool] = []

    class FakeRichOutput:
        text = ""

        def append_plain_text(self, text: str) -> None:
            self.text += text

        def write(self, renderable: object, **_kwargs: object) -> None:
            written.append(renderable)

        def scroll_end(self, animate: bool = False) -> None:
            scrolled.append(bool(animate))

    fake_widget = FakeRichOutput()

    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)

    app_instance._write_output("Summary\n\nDetails")

    assert fake_widget.text == "Summary\n\nDetails\n"
    assert scrolled == [False]


def test_textual_write_output_inserts_spacing_before_target_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    written: list[object] = []
    scrolled: list[bool] = []

    class FakeRichOutput:
        def __init__(self) -> None:
            self.text = ""

        def append_plain_text(self, text: str) -> None:
            self.text += text

        def write(self, renderable: object, **_kwargs: object) -> None:
            written.append(renderable)

        def scroll_end(self, animate: bool = False) -> None:
            scrolled.append(bool(animate))

    fake_widget = FakeRichOutput()

    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)

    app_instance._write_output("Analyze output")
    app_instance._write_output("=== Target: DemoLib ===")

    assert fake_widget.text == "Analyze output\n=== Target: DemoLib ===\n"
    assert isinstance(written[0], Text)
    assert str(written[0]) == "Analyze output"
    assert written[1] == ""
    assert isinstance(written[2], Rule)


def test_textual_write_output_caps_retained_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )

    class FakeRichOutput:
        def __init__(self) -> None:
            self.text = ""
            self._plain_text_parts: list[str] = []

        def clear(self) -> None:
            self.text = ""

        def append_plain_text(self, text: str) -> None:
            self._plain_text_parts.append(text)
            self.text += text

        def write(self, _renderable: object, **_kwargs: object) -> None:
            return None

        def scroll_end(self, animate: bool = False) -> None:
            return None

    fake_widget = FakeRichOutput()

    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)

    app_instance._write_output("\n".join(f"line {index}" for index in range(6005)))

    assert len(app_instance._session_output_lines) == 4000
    assert app_instance._session_output_lines[0] == "line 2005"
    assert app_instance._session_output_dropped_line_count == 2005
    assert app_instance._output_title_text() == "Run log - retaining last 4000 lines"
    assert fake_widget.text.startswith("line 2005\n")
    assert "line 2004\n" not in fake_widget.text


def test_textual_write_output_rebuilds_in_batches_after_retention(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"], "output": {"retention_lines": 100}}
    )

    class FakeRichOutput:
        def __init__(self) -> None:
            self.text = ""
            self._plain_text_parts: list[str] = []

        def clear(self) -> None:
            self.text = ""

        def append_plain_text(self, text: str) -> None:
            self._plain_text_parts.append(text)
            self.text += text

        def write(self, _renderable: object, **_kwargs: object) -> None:
            return None

        def scroll_end(self, animate: bool = False) -> None:
            return None

    fake_widget = FakeRichOutput()
    retained_sizes_at_rebuild: list[int] = []
    original_rebuild = app_instance._rebuild_output_widget

    def _rebuild_and_record(widget: app_textual_actions_module._WidgetHandle) -> None:
        retained_sizes_at_rebuild.append(len(app_instance._session_output_lines))
        original_rebuild(widget)

    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)
    monkeypatch.setattr(app_instance, "_rebuild_output_widget", _rebuild_and_record)

    for index in range(1000):
        app_instance._write_output(f"line {index}")

    assert len(app_instance._session_output_lines) == 100
    assert retained_sizes_at_rebuild
    assert set(retained_sizes_at_rebuild) == {100}
    assert len(retained_sizes_at_rebuild) <= 20


def test_textual_write_output_promotes_target_load_error_to_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )

    class FakeRichOutput:
        def __init__(self) -> None:
            self.text = ""
            self._plain_text_parts: list[str] = []

        def append_plain_text(self, text: str) -> None:
            self._plain_text_parts.append(text)
            self.text += text

        def write(self, _renderable: object, **_kwargs: object) -> None:
            return None

        def scroll_end(self, animate: bool = False) -> None:
            return None

    fake_widget = FakeRichOutput()
    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)

    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_show_error_modal", lambda title, message: shown.append((title, message)))

    app_instance._write_output("=== Target: EveryIssueMain ===")
    app_instance._write_output("? Failed to load target:")
    app_instance._write_output("Target 'EveryIssueMain' was not parsed.\nMissing/failed targets: none")

    assert len(shown) == 1
    title, message = shown[0]
    assert title == "Failed to load target"
    assert "EveryIssueMain" in message
    assert "was not parsed" in message
    assert "Missing/failed targets" in message
    assert fake_widget.text.endswith("Missing/failed targets: none\n")


def test_textual_write_output_ignores_plain_target_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )

    class FakeRichOutput:
        def __init__(self) -> None:
            self.text = ""
            self._plain_text_parts: list[str] = []

        def append_plain_text(self, text: str) -> None:
            self._plain_text_parts.append(text)
            self.text += text

        def write(self, _renderable: object, **_kwargs: object) -> None:
            return None

        def scroll_end(self, animate: bool = False) -> None:
            return None

    fake_widget = FakeRichOutput()
    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: fake_widget)

    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_show_error_modal", lambda title, message: shown.append((title, message)))

    app_instance._write_output("=== Target: DemoLib ===")
    app_instance._write_output("Report: Variable issues")
    app_instance._write_output("Status: ok")

    assert shown == []
    assert fake_widget.text == "=== Target: DemoLib ===\nReport: Variable issues\nStatus: ok\n"


def test_textual_output_trim_keeps_the_readers_scroll_position() -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"], "output": {"retention_lines": 100}}
    )

    class ScrollableOutput:
        is_vertical_scroll_end = False
        scroll_y = 120.0

        def __init__(self) -> None:
            self.scroll_targets: list[float] = []

        def clear(self) -> None:
            return None

        def write(self, _renderable: object, **_kwargs: object) -> None:
            return None

        def scroll_to(self, y: float | None = None, **_kwargs: object) -> None:
            if y is not None:
                self.scroll_targets.append(y)

        def scroll_end(self, animate: bool = False) -> None:
            return None

        def append_plain_text(self, _text: str) -> None:
            return None

    output = ScrollableOutput()
    app_instance.query_one = lambda *_args, **_kwargs: output  # type: ignore[method-assign]

    app_instance._write_output("\n".join(f"line {index}" for index in range(200)))

    assert len(app_instance._session_output_lines) == 100
    # 100 lines left the top of the log, so the same text now sits 100 lines
    # higher in the rebuilt widget.
    assert output.scroll_targets == [20.0]


def test_textual_lowering_output_retention_trims_the_live_log_immediately() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"], "output": {"retention_lines": 4000}}
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._session_output_lines = [f"line {index}" for index in range(300)]
            app_instance._cfg["output"] = {"retention_lines": 100}

            app_instance._mark_settings_changed("Updated session output retention.")

            # The trim runs before the confirmation line is written.
            assert app_instance._session_output_lines[0] == "line 200"
            assert app_instance._session_output_dropped_line_count == 200
            assert len(app_instance._session_output_lines) <= 101

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Output rendering
# ---------------------------------------------------------------------------


def test_textual_render_phase_header_uses_a_rule() -> None:
    rendered = app_textual_actions_module._render_output_line("[2/5] Loading")

    assert isinstance(rendered, Rule)
    assert "[2/5] Loading" in str(rendered.title)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Validation warnings: 2", "Validation warnings: 2"),
        ("Issues: 0", "Issues: 0"),
        ("Issues: 3", "Issues: 3"),
        ("Target: DemoLib", "Target: DemoLib"),
        ("Moduletype:", "Moduletype:"),
        ("SingleModule:", "SingleModule:"),
        ("1. Run analysis", "1. Run analysis"),
        ("   2. Nested step", "   2. Nested step"),
        ("No warnings found.", "No warnings found."),
        ("- plain bullet", "- plain bullet"),
        ("- [warning] check this", "- [warning] check this"),
        ("* star bullet", "* star bullet"),
        ("    indented detail", "    indented detail"),
    ],
)
def test_textual_render_output_line_styles_each_line_shape(line: str, expected: str) -> None:
    rendered = app_textual_actions_module._render_output_line(line)

    assert isinstance(rendered, Text)
    assert str(rendered) == expected


def test_textual_append_output_line_without_rich_pane_still_writes() -> None:
    app_instance = make_textual_app()
    written: list[object] = []

    def _write(content: object, *, scroll_end: bool = True) -> None:
        written.append(content)

    widget = SimpleNamespace(write=_write)

    result = app_textual_actions_module._append_output_line_to_widget(
        app_instance,
        cast(app_textual_actions_module._WidgetHandle, widget),
        "plain line",
        previous_line="previous line",
    )

    assert result == "plain line"
    assert len(written) == 1
    assert str(written[0]) == "plain line"


# ---------------------------------------------------------------------------
# Interaction queue and task helpers
# ---------------------------------------------------------------------------


def test_textual_pending_interaction_queue_is_created_lazily() -> None:
    app_instance = make_textual_app()
    app_instance._pending_interactions = None

    queue = app_textual_actions_module._pending_interaction_queue(app_instance)

    assert app_instance._pending_interactions is queue
    assert list(queue) == []
    assert app_textual_actions_module._pending_interaction_queue(app_instance) is queue


class _CancelledTask:
    def __init__(self) -> None:
        self.callbacks: list[Callable[[object], object]] = []
        self.exception_called = False

    def add_done_callback(self, callback: Callable[[object], object]) -> None:
        self.callbacks.append(callback)

    def cancelled(self) -> bool:
        return True

    def exception(self) -> BaseException | None:
        self.exception_called = True
        raise AssertionError("a cancelled task must not be inspected")

    def finish(self) -> None:
        for callback in tuple(self.callbacks):
            callback(self)


def test_textual_track_ui_task_creates_set_and_skips_cancelled_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    app_instance._pending_ui_tasks = None
    reported: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reported.append((title, message)))
    task = _CancelledTask()

    app_textual_actions_module._track_ui_task(app_instance, cast("asyncio.Task[None]", task))

    assert app_instance._pending_ui_tasks == {task}

    task.finish()

    assert app_instance._pending_ui_tasks == set()
    assert task.exception_called is False
    assert reported == []


@pytest.mark.parametrize("with_fallback", [True, False])
def test_textual_schedule_coroutine_falls_back_when_no_loop_is_running(
    monkeypatch: pytest.MonkeyPatch, with_fallback: bool
) -> None:
    app_instance = make_textual_app()
    fallbacks: list[str] = []

    def _no_loop() -> asyncio.AbstractEventLoop:
        raise RuntimeError("no running loop")

    monkeypatch.setattr(asyncio, "get_running_loop", _no_loop)
    fallback: Callable[[], None] | None = (lambda: fallbacks.append("fallback")) if with_fallback else None

    async def _never_scheduled() -> None:
        raise AssertionError("the coroutine factory must not run without a loop")

    app_instance._schedule_ui_coroutine(_never_scheduled, fallback_fn=fallback)

    assert fallbacks == (["fallback"] if with_fallback else [])


def test_textual_complete_request_keeps_an_already_resolved_result() -> None:
    app_instance = make_textual_app()
    request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")

    app_textual_actions_module._complete_request(app_instance, request, "first")
    app_textual_actions_module._complete_request(app_instance, request, "second")

    assert request.response == "second"
    assert request.result_future.result() == "first"


def test_textual_resolve_request_ignores_a_request_it_does_not_own() -> None:
    app_instance = make_textual_app()
    active = app_textual_shared_module.InteractionRequest(kind="confirm", message="Active?")
    stale = app_textual_shared_module.InteractionRequest(kind="confirm", message="Stale?")
    app_instance._active_request = active

    app_textual_actions_module._resolve_request(app_instance, stale, True)

    assert app_instance._active_request is active
    assert stale.result_future.done() is False

    app_instance._active_request = None


def test_textual_resolve_request_without_a_pane_still_completes() -> None:
    app_instance = make_textual_app()
    request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Continue?")
    responses: list[object] = []
    app_instance._active_request = request
    app_instance._active_request_callback = responses.append
    app_instance._interaction_pane = None
    app_instance._interaction_previous_focus = None

    app_textual_actions_module._resolve_request(app_instance, request, True)

    assert app_instance._active_request is None
    assert request.result_future.result() is True
    assert responses == [True]


def test_textual_number_prompt_restores_shell_state_when_the_screen_fails_to_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            request = app_textual_shared_module.InteractionRequest(
                kind="prompt", numeric=True, title="Set limit", message="Enter MB", default="32"
            )

            def _fail_push(*_args: object, **_kwargs: object) -> None:
                raise RuntimeError("screen failed")

            with monkeypatch.context() as patch:
                patch.setattr(app_instance, "_refresh_shell_state", lambda: None)
                patch.setattr(app_instance, "push_screen", _fail_push)

                with pytest.raises(RuntimeError, match="screen failed"):
                    app_instance.present_request(request)

            assert app_instance._active_request is None
            assert app_instance._active_request_callback is None
            assert app_instance._interaction_previous_focus is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Summary and output helpers
# ---------------------------------------------------------------------------


def test_textual_project_label_falls_back_when_the_file_is_named_for_the_suffix(tmp_path: Path) -> None:
    project = SattLintProjectFile(path=tmp_path / ".slproj", data=DEFAULT_PROJECT_DICT)

    assert app_textual_actions_module._project_display_name(project) == tmp_path.name


def test_textual_project_label_prefers_the_named_configuration_file_stem(tmp_path: Path) -> None:
    project = SattLintProjectFile(path=tmp_path / "named.slproj", data=DEFAULT_PROJECT_DICT)

    assert app_textual_actions_module._project_display_name(project) == "named"


def test_textual_refresh_summary_returns_before_querying_without_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    queried: list[str] = []

    def _unexpected_query(selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise AssertionError("an empty shell must not query widgets")

    monkeypatch.setattr(app_instance, "query_one", _unexpected_query)

    app_instance._refresh_summary()

    assert queried == []


def test_textual_refresh_summary_survives_missing_status_widgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            progress: list[str] = []
            shown: list[tuple[str, str]] = []
            monkeypatch.setattr(app_instance, "_refresh_status_progress", lambda: progress.append("progress"))
            base_query = app_instance.query_one
            missing_error = NoMatches

            def _missing_project(selector: str, *args: object, **kwargs: object) -> object:
                if selector == "#status-project":
                    raise missing_error("missing project widget")
                return base_query(selector, *args, **kwargs)

            monkeypatch.setattr(app_instance, "query_one", _missing_project)

            app_instance._refresh_summary()

            assert progress == []

            project_widget = SimpleNamespace(update=lambda text: shown.append(("project", str(text))))

            def _missing_summary(selector: str, *args: object, **kwargs: object) -> object:
                if selector == "#status-project":
                    return project_widget
                if selector == "#status-summary":
                    raise missing_error("missing summary widget")
                return base_query(selector, *args, **kwargs)

            monkeypatch.setattr(app_instance, "query_one", _missing_summary)

            app_instance._refresh_summary()

            assert progress == ["progress"]
            assert shown
            assert shown[0][0] == "project"

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("=== Target: DemoLib ===", True),
        ("[1/2] Loading", True),
        ("--- Section ---", True),
        ("plain line", False),
        ("", False),
    ],
)
def test_textual_section_header_detection(line: str, expected: bool) -> None:
    assert app_textual_actions_module._looks_like_section_header(line) is expected


@pytest.mark.parametrize("text", ["", "   ", "=== Target: Other ===", "[1/2] Loading", "--- Section ---"])
def test_textual_pending_target_error_ignores_section_output(text: str) -> None:
    app_instance = make_textual_app()
    app_instance._pending_error_target_name = "DemoLib"

    assert app_textual_actions_module._capture_error_modal_output(app_instance, text) is None
    assert app_instance._pending_error_target_name is None


def test_textual_write_output_ignores_empty_text() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._clear_session_output()

            app_instance._write_output("")

            assert app_instance._session_output_lines == []
            assert getattr(app_instance.query_one("#output"), "text", "") == ""

    asyncio.run(_run())


def test_textual_clear_output_and_refocus_without_analyzer_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            base_query = app_instance.query_one
            missing_error = NoMatches
            analyzer_selector = f"#{app_textual_shared_module._ANALYZER_LIST_ID_PREFIX}analyzers"

            def _missing_analyzer(selector: str, *args: object, **kwargs: object) -> object:
                if selector == analyzer_selector:
                    raise missing_error("missing analyzer list")
                return base_query(selector, *args, **kwargs)

            monkeypatch.setattr(app_instance, "query_one", _missing_analyzer)
            focused: list[object] = []
            monkeypatch.setattr(app_instance, "set_focus", lambda widget: focused.append(widget))

            app_instance._clear_output_and_refocus()

            assert focused == [None]

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Action dispatch and copy/back behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action_name", "delegate_name", "expected_argument", "has_argument"),
    [
        ("action_show_help", "_handle_toolbar_action", "action-help", True),
        ("action_toggle_results_empty", "_toggle_results_show_empty_analyzers", None, False),
        ("action_quit_shell", "_handle_toolbar_action", "action-quit", True),
    ],
)
def test_textual_action_handlers_delegate_to_their_target(
    monkeypatch: pytest.MonkeyPatch,
    action_name: str,
    delegate_name: str,
    expected_argument: object,
    has_argument: bool,
) -> None:
    app_instance = make_textual_app()
    calls: list[object] = []

    if has_argument:

        def _with_argument(value: object) -> None:
            calls.append(value)

        monkeypatch.setattr(app_instance, delegate_name, _with_argument)
    else:

        def _without_argument() -> None:
            calls.append("called")

        monkeypatch.setattr(app_instance, delegate_name, _without_argument)

    getattr(app_instance, action_name)()

    assert calls == ([expected_argument] if has_argument else ["called"])


def test_textual_copy_output_survives_a_missing_output_pane(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    copied: list[str] = []
    missing_error = NoMatches
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "copy_to_clipboard", lambda text: copied.append(text))
    monkeypatch.setattr(
        app_instance,
        "query_one",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(missing_error("missing output")),
    )

    app_instance.action_copy_output()

    assert written == []
    assert copied == []


def test_textual_copy_output_reports_empty_output_and_copies_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    copied: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "copy_to_clipboard", lambda text: copied.append(text))

    empty = SimpleNamespace(selected_text="", text="")
    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: empty)

    app_instance.action_copy_output()

    assert written == ["Nothing is available in the Run log yet."]
    assert copied == []

    selected = SimpleNamespace(selected_text="abc", text="abcdef")
    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: selected)

    app_instance.action_copy_output()

    assert copied == ["abc"]
    assert written[-1] == "Copied 3 character(s) from the Run log."


@pytest.mark.parametrize(
    ("interaction_active", "active_view", "expected"),
    [
        (True, "results", []),
        (False, "analyze", []),
        (False, "results", ["analyze"]),
    ],
)
def test_textual_back_action_returns_to_analyze(
    monkeypatch: pytest.MonkeyPatch,
    interaction_active: bool,
    active_view: str,
    expected: list[str],
) -> None:
    app_instance = make_textual_app()
    activated: list[str] = []
    monkeypatch.setattr(app_instance, "_activate_view", lambda name: activated.append(name))
    app_instance._active_request = (
        app_textual_shared_module.InteractionRequest(kind="confirm", message="Open?") if interaction_active else None
    )
    app_instance._active_view = active_view

    app_instance.action_back()

    assert activated == expected


def test_textual_cancel_run_is_silent_while_quitting(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._quitting = True
    cancelled: list[dict[str, object]] = []
    cancellation = AnalysisCancellation()
    monkeypatch.setattr(cancellation, "cancel", lambda **kwargs: cancelled.append(kwargs))
    app_instance._active_cancellation = cancellation
    monkeypatch.setattr(
        app_instance,
        "_write_output",
        lambda _text: (_ for _ in ()).throw(AssertionError("a quitting shell must stay silent")),
    )

    app_instance.action_cancel_run()

    assert cancelled == []


# ---------------------------------------------------------------------------
# Starting an action
# ---------------------------------------------------------------------------


def test_textual_start_action_refuses_while_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._busy = True
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(
        app_instance,
        "_start_action_thread",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not start a busy action")),
    )

    app_instance._start_action("Run selected analyses", lambda: None, action_id="action-analyze")

    assert written == ["Another action is still running. Wait for it to finish first."]


@pytest.mark.parametrize(
    ("raised", "expected_outputs", "expect_exit"),
    [
        (RuntimeError("quit requested"), [], True),
        (KeyboardInterrupt(), ["Run selected analyses interrupted."], False),
    ],
)
def test_textual_start_action_handles_quit_errors_and_interrupts(
    monkeypatch: pytest.MonkeyPatch,
    raised: BaseException,
    expected_outputs: list[str],
    expect_exit: bool,
) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    exits: list[str] = []
    finished: list[object] = []
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "exit", lambda: exits.append("exit"))
    monkeypatch.setattr(app_instance, "_finish_action", lambda *_args, **_kwargs: finished.append("finished"))
    monkeypatch.setattr(
        app_instance,
        "call_from_thread",
        lambda callback, *args, **kwargs: callback(*args, **kwargs),
    )

    def _run_inline(work: Callable[[], object], *, label: str, action_id: str) -> threading.Thread:
        assert label == "Run selected analyses"
        assert action_id == "action-analyze"
        work()
        return threading.Thread(target=lambda: None)

    monkeypatch.setattr(app_instance, "_start_action_thread", _run_inline)

    def _action() -> None:
        raise raised

    app_instance._start_action("Run selected analyses", _action, action_id="action-analyze")

    assert written[0] == "Starting Run selected analyses... Live output is shown in the Run log."
    assert written[1:] == expected_outputs
    assert exits == (["exit"] if expect_exit else [])
    assert len(finished) == 1


# ---------------------------------------------------------------------------
# Results placeholder and AST refresh completion
# ---------------------------------------------------------------------------


def test_textual_results_no_project_resets_tree_findings_and_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        resets: list[tuple[str, object | None]] = []
        updates: list[object] = []
        tree = app_textual_results_module._ResultsTree("", id="results-tree")
        monkeypatch.setattr(tree, "reset", lambda label, *, data: resets.append((label, data)))
        findings = app_textual_results_module._FindingsReport("", on_toggle_ack=lambda _run_id, _key: None)
        monkeypatch.setattr(findings, "update", lambda content: updates.append(content))
        app_instance._results_tree_widget = tree
        app_instance._results_findings_widget = findings
        app_instance._results_run_summaries = [
            RunSummary(
                run_id="run-1",
                started_at="s",
                finished_at="f",
                project_tag="Root",
                target_count=1,
                analyzer_count=1,
                issue_count=0,
                cancelled=False,
            )
        ]
        app_instance._selected_run_record = RunRecord(
            run_id="run-1", started_at="s", finished_at="f", project_tag="Root"
        )
        app_instance._selected_results_module = app_textual_results_module._ModuleSelection(
            RunTargetRecord(target_name="Root"), ("Root",), {}
        )
        app_instance._results_tree_run_id = "run-1"
        app_instance._results_tree_render_key = "key-1"
        app_instance._results_acknowledged = frozenset({"run-1"})
        app_instance._results_navigation = app_textual_results_module._ModuleNavigation()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._show_results_no_project()
            await pilot.pause()

            assert resets == [(app_textual_shared_module.NO_PROJECT_NOTICE, None)]
            assert updates == [app_textual_shared_module.NO_PROJECT_NOTICE]
            assert app_instance._results_run_summaries == []
            assert app_instance._selected_run_record is None
            assert app_instance._selected_results_module is None
            assert app_instance._results_tree_run_id is None
            assert app_instance._results_tree_render_key is None
            assert app_instance._results_acknowledged == frozenset()
            assert app_instance._results_navigation is None
            item = app_instance.query_one("#results-runs-list", ListView).children[0]
            assert isinstance(item, ListItem)
            notice_widget = item.children[0]
            assert isinstance(notice_widget, app_textual_shared_module._CompatStatic)
            notice = str(notice_widget.renderable)
            assert app_textual_shared_module.NO_PROJECT_NOTICE in notice

    asyncio.run(_run())


def test_textual_ast_refresh_failure_reports_issues_without_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    refreshed: list[Callable[[], object]] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "call_after_refresh", lambda callback: refreshed.append(callback))

    result = app_textual_widgets_module._AstRefreshModalResult(ok=False, output="")

    app_instance._finish_project_ast_refresh(result)

    assert written == [
        "Parser AST cache refresh reported issues. You can continue; stale entries will rebuild on demand."
    ]
    assert app_instance._ast_refresh_pending is False
    assert len(refreshed) == 1


def test_textual_ast_refresh_failure_writes_the_child_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "call_after_refresh", lambda _callback: None)

    result = app_textual_widgets_module._AstRefreshModalResult(ok=False, output="cache line\n")

    app_instance._finish_project_ast_refresh(result)

    assert written == [
        "cache line",
        "Parser AST cache refresh reported issues. You can continue; stale entries will rebuild on demand.",
    ]


def test_render_status_message_ignores_an_unmounted_or_incomplete_shell() -> None:
    app_instance = make_textual_app()
    app_instance._render_status_message()

    queried: list[str] = []

    def _missing(selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise NoMatches("missing widget")

    host = cast(
        "app_textual_actions_module._ActionsHost",
        SimpleNamespace(
            children=(object(),),
            _status_message_level="info",
            query_one=_missing,
        ),
    )

    app_textual_actions_module._render_status_message(host)

    # The first widget lookup fails, so the renderer bails before touching state.
    assert queried == ["#status-message"]


def test_numeric_prompt_cancel_resolves_the_default_value() -> None:
    request = app_textual_shared_module.InteractionRequest(kind="prompt", numeric=True, default="32")
    pushed: list[Callable[[object], None]] = []
    resolved: list[tuple[object, object]] = []

    def _push_screen(_screen: object, callback: Callable[[object], None]) -> None:
        pushed.append(callback)

    host = cast(
        "app_textual_actions_module._ActionsHost",
        SimpleNamespace(
            focused=None,
            _active_request=None,
            _active_request_callback=None,
            _interaction_pane=None,
            _interaction_previous_focus=None,
            _refresh_shell_state=lambda: None,
            push_screen=_push_screen,
            _resolve_request=lambda pending, result: resolved.append((pending, result)),
        ),
    )

    app_textual_actions_module._present_number_request(host, request, None)
    pushed[0](None)

    assert request.cancelled is True
    assert resolved == [(request, "32")]


# ---------------------------------------------------------------------------
# Project picker and configuration deletion
# ---------------------------------------------------------------------------


def test_textual_open_project_browser_starts_in_the_projects_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    projects_dir = tmp_path / "picker-projects"
    projects_dir.mkdir()
    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", lambda: projects_dir)
    pushed: list[tuple[object, object | None]] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    app_instance._open_project_browser()

    assert len(pushed) == 1
    screen, _callback = pushed[0]
    assert isinstance(screen, app_textual_widgets_module._ProjectPickerScreen)
    assert screen._projects_dir == projects_dir


def test_textual_open_project_browser_falls_back_to_the_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    monkeypatch.setattr(
        app_textual_actions_module.config_module,
        "get_projects_dir",
        lambda: tmp_path / "missing-projects",
    )
    pushed: list[tuple[object, object | None]] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    app_instance._open_project_browser()

    screen, _callback = pushed[0]
    assert isinstance(screen, app_textual_widgets_module._ProjectPickerScreen)
    assert screen._projects_dir == Path.cwd().resolve()


def _captured_project_picker_callback(
    monkeypatch: pytest.MonkeyPatch, app_instance: app_textual.SattLintTextualApp, projects_dir: Path
) -> Callable[[object], object]:
    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", lambda: projects_dir)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda _screen, callback=None: captured.update(callback=callback),
    )
    app_instance._open_project_browser()
    callback = captured["callback"]
    assert callable(callback)
    return callback


def test_textual_project_picker_open_loads_the_selected_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    project = init_project(tmp_path / "picked" / ".slproj")
    loaded: list[object] = []
    written: list[str] = []
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_load_project_object", lambda value: loaded.append(value))
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))

    callback = _captured_project_picker_callback(monkeypatch, app_instance, tmp_path)

    callback(project.path)

    assert [getattr(value, "path", None) for value in loaded] == [project.path]
    assert written == [f"Opened configuration: {project.path.name}"]
    assert reports == []


def test_textual_reopening_the_same_configuration_keeps_the_run_log(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app(project=False)
    cleared: list[str] = []
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: cleared.append("clear"))
    monkeypatch.setattr(app_instance, "_refresh_project_scan", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_start_project_ast_refresh", lambda: None)

    project = init_project(tmp_path / "reopened" / ".slproj")
    app_instance._apply_loaded_project(project)

    assert cleared == ["clear"]

    app_instance._apply_loaded_project(project)

    assert cleared == ["clear"]

    other_project = init_project(tmp_path / "other" / ".slproj")
    app_instance._apply_loaded_project(other_project)

    assert cleared == ["clear", "clear"]


def test_textual_project_picker_open_reports_a_load_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app_instance = make_textual_app()
    loaded: list[object] = []
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_load_project_object", lambda value: loaded.append(value))
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))

    callback = _captured_project_picker_callback(monkeypatch, app_instance, tmp_path)

    callback(tmp_path / "broken" / ".slproj")

    assert loaded == []
    assert len(reports) == 1
    assert reports[0][0] == "Failed to load configuration"
    assert reports[0][1].startswith("Failed to load configuration:")


def test_textual_project_picker_routes_deletes_and_ignores_other_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    written: list[str] = []
    deleted: list[Path] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "_confirm_delete_configuration", lambda path: deleted.append(path))

    callback = _captured_project_picker_callback(monkeypatch, app_instance, tmp_path)
    target = tmp_path / "gone.slproj"

    callback(None)
    callback("not a project result")

    assert deleted == []

    callback(("delete", target))

    assert deleted == [target]
    assert written == []


def test_textual_delete_configuration_cancel_keeps_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    written: list[str] = []
    opened: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda **_kwargs: opened.append("open"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )

    app_instance._confirm_delete_configuration(project_path)

    callback = captured["callback"]
    assert callable(callback)
    callback(False)

    assert written == ["Delete canceled."]
    assert project_path.is_file()
    assert opened == []


def test_textual_delete_open_configuration_clears_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    app_instance._dirty = True
    app_instance._analyze_selected_entry_ids.add("variables")
    written: list[str] = []
    opened: list[str] = []
    for name in ("_clear_session_output", "_refresh_summary", "_refresh_view", "_refresh_shell_state"):
        monkeypatch.setattr(app_instance, name, lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda **_kwargs: opened.append("open"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )

    app_instance._confirm_delete_configuration(project_path)

    callback = captured["callback"]
    assert callable(callback)
    callback(True)

    assert project_path.exists() is False
    assert app_instance._project is None
    assert app_instance._project_path is None
    assert app_instance._cfg == app_instance._app_only_cfg
    assert app_instance._dirty is False
    assert app_instance._analyze_selected_entry_ids == set()
    assert written[-1] == f"Deleted configuration: {project_path.name}"
    assert opened == ["open"]


def test_textual_delete_other_configuration_keeps_the_open_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    current_project = app_instance._project
    other_project = init_project(tmp_path / "other" / ".slproj")
    written: list[str] = []
    opened: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda **_kwargs: opened.append("open"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )

    app_instance._confirm_delete_configuration(other_project.path)

    callback = captured["callback"]
    assert callable(callback)
    callback(True)

    assert other_project.path.exists() is False
    assert app_instance._project is current_project
    assert written[-1] == f"Deleted configuration: {other_project.path.name}"
    assert opened == ["open"]


def test_textual_delete_configuration_reports_a_failed_unlink(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app_instance = make_textual_app()
    missing_path = tmp_path / "missing.slproj"
    reports: list[tuple[str, str]] = []
    opened: list[str] = []
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda **_kwargs: opened.append("open"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )

    app_instance._confirm_delete_configuration(missing_path)

    callback = captured["callback"]
    assert callable(callback)
    callback(True)

    assert len(reports) == 1
    assert reports[0][0] == "Failed to delete configuration"
    assert reports[0][1].startswith("Failed to delete configuration:")
    assert opened == []


def test_textual_deleting_two_configurations_reopens_a_working_picker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The reopened picker must still deliver its delete request.

    The picker is reopened from the delete confirmation, so the new screen's
    dismissal callback must not be bound to the interaction pane that asked
    for it, which is removed while the confirmation resolves.
    """

    async def _run() -> None:
        projects_dir = tmp_path / "managed"
        projects_dir.mkdir()
        for name in ("Alpha", "Beta"):
            (projects_dir / f"{name}.slproj").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", lambda: projects_dir)
        app_instance = make_textual_app(project=False)

        async def _settle() -> None:
            for _ in range(4):
                await pilot.pause()

        async with app_instance.run_test() as pilot:
            app_instance._open_project_browser()
            await _settle()
            assert isinstance(app_instance.screen, app_textual_widgets_module._ProjectPickerScreen)

            await pilot.click("#project-picker-delete")
            await _settle()
            await pilot.click("#yes")
            await _settle()

            assert (projects_dir / "Alpha.slproj").exists() is False
            assert isinstance(app_instance.screen, app_textual_widgets_module._ProjectPickerScreen)

            await pilot.click("#project-picker-delete")
            await _settle()
            await pilot.click("#yes")
            await _settle()

            assert (projects_dir / "Beta.slproj").exists() is False
            assert list(projects_dir.iterdir()) == []

    asyncio.run(_run())


def test_textual_has_saved_configurations_returns_false_on_os_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unreadable() -> Path:
        raise OSError("unreadable")

    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", _unreadable)

    assert app_textual_actions_module._has_saved_configurations() is False


# ---------------------------------------------------------------------------
# New configuration path resolution
# ---------------------------------------------------------------------------


def test_textual_new_project_ignores_an_active_request(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", message="Already asking")
    presented: list[object] = []
    monkeypatch.setattr(app_instance, "present_request", lambda *args, **kwargs: presented.append(args))

    app_instance._new_project()

    assert presented == []


def test_textual_new_project_accepts_only_a_configuration_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(exist_ok=True)
    monkeypatch.setattr("sattlint.config.get_projects_dir", lambda: projects_dir)
    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    loaded: list[SattLintProjectFile] = []
    written: list[str] = []
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_load_project_object", lambda project: loaded.append(project))
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))
    (projects_dir / "nested").mkdir()
    (tmp_path / "absolute-dir").mkdir()

    app_instance._new_project()

    callback = captured["callback"]
    assert callable(callback)
    callback("Demo.slproj")
    callback("Another Name")
    callback("nested/Demo")
    callback("../escape")
    callback(".hidden")
    callback("con")
    callback("")

    expected_paths = [projects_dir / "Demo.slproj", projects_dir / "Another Name.slproj"]
    assert [project.path for project in loaded] == [path.resolve() for path in expected_paths]
    for path in expected_paths:
        assert path.is_file()
    assert not (projects_dir / "nested" / "Demo.slproj").exists()
    assert not (projects_dir / ".hidden.slproj").exists()
    assert not (tmp_path / "escape.slproj").exists()
    assert sum(message.startswith("Created configuration") for message in written) == len(expected_paths)
    assert sum("invalid" in message for message in written) == 5
    assert len(written) == len(expected_paths) + 5
    assert reports == []


# ---------------------------------------------------------------------------
# JSON/narrowing helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("not a pair", False),
        (("delete",), False),
        (("delete", Path("/tmp/x"), "extra"), False),
        (("delete", Path("/tmp/x")), True),
        (("delete", "/tmp/x"), False),
        (("open", Path("/tmp/x")), False),
    ],
)
def test_textual_is_delete_request(value: object, expected: bool) -> None:
    assert app_textual_actions_module._is_delete_request(value) is expected


@pytest.mark.parametrize("value", [None, True, 7, 1.5, "text"])
def test_textual_json_value_copy_preserves_scalars(value: object) -> None:
    assert app_textual_actions_module._json_value_copy(value) == value


def test_textual_json_value_copy_copies_lists_and_mappings() -> None:
    copied = app_textual_actions_module._json_value_copy([1, {"a": [2]}])
    keyed = app_textual_actions_module._json_value_copy({1: "value"})

    assert copied == [1, {"a": [2]}]
    assert keyed == {"1": "value"}


@pytest.mark.parametrize("value", [object(), {1, 2}, Path("/tmp")])
def test_textual_json_value_copy_rejects_non_json_values(value: object) -> None:
    with pytest.raises(ValueError, match="not a value a project file can hold"):
        app_textual_actions_module._json_value_copy(value)


def test_textual_json_object_copy_returns_empty_for_non_mappings() -> None:
    assert app_textual_actions_module._json_object_copy(None) == {}
    assert app_textual_actions_module._json_object_copy([1]) == {}
    assert app_textual_actions_module._json_object_copy({"analysis": {"x": 1}}) == {"analysis": {"x": 1}}


@pytest.mark.parametrize(
    ("cfg_raw", "expected"),
    [
        ({}, "official"),
        ({"mode": "official"}, "official"),
        ({"mode": "draft"}, "draft"),
        ({"mode": " DRAFT "}, "draft"),
        ({"mode": "experimental"}, "official"),
        ({"mode": None}, "official"),
    ],
)
def test_textual_config_mode_writes_only_a_supported_mode(cfg_raw: dict[str, object], expected: str) -> None:
    assert app_textual_actions_module._config_mode(cfg_raw) == expected


def test_textual_string_list_config_value_copies_matching_strings() -> None:
    configured = ["TargetA", "TargetB"]

    copied = app_textual_actions_module._string_list_config_value(
        {"analyzed_programs_and_libraries": configured}, "analyzed_programs_and_libraries"
    )

    assert copied == ["TargetA", "TargetB"]
    assert copied is not configured


def test_textual_string_list_config_value_writes_every_entry_as_text() -> None:
    copied = app_textual_actions_module._string_list_config_value(
        {"other_lib_dirs": [Path("libs/core"), "libs/extra", 3]}, "other_lib_dirs"
    )

    assert copied == [str(Path("libs/core")), "libs/extra", "3"]


@pytest.mark.parametrize("value", [None, "text", {"path": "libs"}, ("libs",), []])
def test_textual_string_list_config_value_returns_empty_without_a_list(value: object) -> None:
    assert app_textual_actions_module._string_list_config_value({"other_lib_dirs": value}, "other_lib_dirs") == []


def test_textual_persist_project_writes_a_loadable_mode_and_text_targets() -> None:
    app_instance = make_textual_app(
        cfg={
            "analyzed_programs_and_libraries": [Path("TargetA")],
            "mode": "experimental",
        }
    )

    assert app_instance._persist_project() is True

    assert app_instance._project is not None
    saved = load_project(app_instance._project.path)
    assert saved.data["mode"] == "official"
    assert saved.data["analyzed_programs_and_libraries"] == ["TargetA"]


def test_textual_persist_project_keeps_an_explicit_draft_mode() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"], "mode": " DRAFT "})

    assert app_instance._persist_project() is True

    assert app_instance._project is not None
    assert load_project(app_instance._project.path).data["mode"] == "draft"


def test_textual_persist_project_reports_invalid_string_capacities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    capacities = standard_string_capacities_dict()
    capacities["string"] = 0
    app_instance._cfg["string_capacities"] = capacities
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))

    assert app_instance._persist_project() is False
    assert len(reports) == 1
    assert reports[0][0] == "Failed to save configuration"


def test_textual_persist_project_keeps_routine_saves_quiet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))

    app_instance._migration_required = True
    assert app_instance._persist_project(report_errors=False) is False

    app_instance._migration_required = False
    capacities = standard_string_capacities_dict()
    capacities["string"] = 0
    app_instance._cfg["string_capacities"] = capacities
    assert app_instance._persist_project(report_errors=False) is False

    assert reports == []


# ---------------------------------------------------------------------------
# Save-configuration routing
# ---------------------------------------------------------------------------


def test_textual_save_configuration_uses_app_settings_in_the_settings_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "settings"
    app_instance._app_settings_unsaved = True
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))

    app_instance.action_save_config()

    assert app_instance._app_settings_unsaved is False
    assert written == ["App settings saved to your user config."]
    assert (tmp_path / "config.toml").is_file()


def test_textual_save_configuration_persists_the_open_project(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "analyze"
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))

    monkeypatch.setattr(app_instance, "_persist_project", lambda: True)

    app_instance.action_save_config()

    assert written == ["Configuration saved."]

    written.clear()
    monkeypatch.setattr(app_instance, "_persist_project", lambda: False)

    app_instance.action_save_config()

    assert written == []


def test_textual_save_configuration_without_any_path_is_a_no_op(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._active_view = "analyze"
    app_instance._config_path = None
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))

    app_instance.action_save_config()

    assert written == []


def test_textual_save_configuration_writes_the_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    saved: list[tuple[Path, object]] = []
    app_instance = make_textual_app(
        project=False,
        save_config_fn=lambda path, cfg: saved.append((path, cfg)),
    )
    app_instance._active_view = "analyze"
    app_instance._config_path = tmp_path / "user.toml"
    app_instance._dirty = True
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": written.append(str(message)))

    app_instance.action_save_config()

    assert len(saved) == 1
    assert saved[0][0] == tmp_path / "user.toml"
    assert app_instance._dirty is False
    assert written == ["Configuration saved."]


def test_textual_save_configuration_reports_a_value_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _save(_path: Path, _cfg: object) -> None:
        raise ValueError("bad value")

    app_instance = make_textual_app(project=False, save_config_fn=_save)
    app_instance._active_view = "analyze"
    app_instance._config_path = tmp_path / "user.toml"
    reports: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))

    app_instance.action_save_config()

    assert reports == [("Save failed", "Save failed: bad value")]


# ---------------------------------------------------------------------------
# Shell state refresh and nav-tab clicks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing_selector", ["#results-delete-run", "#results-runs-list"])
def test_textual_shell_state_survives_missing_optional_results_widgets(
    monkeypatch: pytest.MonkeyPatch, missing_selector: str
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            base_query = app_instance.query_one
            missing_error = NoMatches

            def _missing(selector: str, *args: object, **kwargs: object) -> object:
                if selector == missing_selector:
                    raise missing_error(f"missing {selector}")
                return base_query(selector, *args, **kwargs)

            monkeypatch.setattr(app_instance, "query_one", _missing)

            app_instance._refresh_shell_state()
            await pilot.pause()

            assert app_instance._active_view == "analyze"

    asyncio.run(_run())


def test_textual_shell_state_leaves_unrelated_selection_lists_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            unrelated = SimpleNamespace(id="unrelated-list", disabled=False)
            monkeypatch.setattr(app_instance, "query", lambda _selector: [unrelated])
            app_instance._busy = True

            app_instance._refresh_shell_state()

            assert unrelated.disabled is False

    asyncio.run(_run())


def test_textual_clicking_a_nav_tab_activates_that_view() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._active_view == "analyze"

            await pilot.click("#nav-tab-results")
            await pilot.pause()

            assert app_instance._active_view == "results"
            assert app_instance.query_one("#nav-tab-results").has_class("nav-tab-active") is True

    asyncio.run(_run())


def _click(widget_id: str | None) -> Click:
    """Build a real click event whose widget carries the given id, if any."""
    widget = None if widget_id is None else Button("", id=widget_id)
    return Click(widget, 0, 0, 0, 0, 1, False, False, False)


def test_textual_nav_click_allows_view_switching_while_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    activated: list[str] = []
    monkeypatch.setattr(app_instance, "_activate_view", lambda name: activated.append(name))

    app_instance.on_click(_click(None))
    assert activated == []

    # A running job no longer blocks a tab click; the click activates the view.
    app_instance._busy = True
    app_instance.on_click(_click("nav-tab-setup"))
    app_instance._busy = False
    assert activated == ["setup"]

    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="confirm", message="Open?")
    app_instance.on_click(_click("nav-tab-setup"))
    app_instance._active_request = None
    assert activated == ["setup"]

    app_instance.on_click(_click("unrelated-widget"))
    assert activated == ["setup"]

    app_instance.on_click(_click("nav-tab-results"))
    assert activated == ["setup", "results"]


def test_textual_refresh_view_survives_a_missing_analyze_list_actions_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            list_actions = app_instance.query_one("#analyze-list-actions")
            list_actions.add_class("is-hidden")
            base_query = app_instance.query_one
            missing_error = NoMatches

            def _missing(selector: str, *args: object, **kwargs: object) -> object:
                if selector == "#analyze-list-actions":
                    raise missing_error("missing analyze list actions")
                return base_query(selector, *args, **kwargs)

            monkeypatch.setattr(app_instance, "query_one", _missing)

            app_instance._refresh_view()
            await pilot.pause()

            assert list_actions.has_class("is-hidden") is True

    asyncio.run(_run())


def test_analysis_setting_button_dispatch_returns_after_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    dispatched: list[str] = []

    def _handle(button_id: str) -> bool:
        dispatched.append(button_id)
        return True

    monkeypatch.setattr(app_instance, "_handle_analysis_setting_button", _handle)

    app_instance.on_button_pressed(Button.Pressed(Button("", id="setup-edit-analysis-cyclomatic_step_threshold")))

    assert dispatched == ["setup-edit-analysis-cyclomatic_step_threshold"]


# ---------------------------------------------------------------------------
# Browsing while an action is busy
# ---------------------------------------------------------------------------


def test_textual_views_and_help_open_while_a_job_is_busy() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._active_job_started_at = time.monotonic()

            app_instance.action_show_results()
            await pilot.pause()

            assert app_instance._active_view == "results"
            assert app_instance._busy is True

            opened: list[str] = []
            app_instance._open_help_popup = lambda: opened.append("help")  # type: ignore[method-assign]
            app_instance.action_show_help()

            assert opened == ["help"]
            assert app_instance._busy is True

    asyncio.run(_run())


def test_textual_open_and_new_configuration_stay_blocked_while_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    calls: list[str] = []
    written: list[str] = []
    monkeypatch.setattr(app_instance, "_open_project_browser", lambda: calls.append("open"))
    monkeypatch.setattr(app_instance, "_new_project", lambda: calls.append("new"))
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    app_instance._busy = True

    app_instance._handle_toolbar_action("menu-file-open-project")
    app_instance._handle_toolbar_action("menu-file-new-project")

    assert calls == []
    assert written == [
        "Another action is still running. Wait for it to finish first.",
        "Another action is still running. Wait for it to finish first.",
    ]


def test_textual_results_browsing_stays_available_while_busy() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._active_view = "results"
            app_instance._selected_run_record = RunRecord(
                run_id="run-busy",
                started_at="2026-12-09T10:00:00Z",
                finished_at="2026-12-09T10:01:00Z",
                project_tag="Root",
            )

            app_instance._refresh_shell_state()
            await pilot.pause()

            assert app_instance.query_one("#results-runs-list", ListView).disabled is False
            assert app_instance.query_one("#results-expand-all", Button).disabled is False
            assert app_instance.query_one("#results-collapse-all", Button).disabled is False
            assert app_instance.query_one("#results-delete-run", Button).disabled is True

            app_instance._busy = False
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert app_instance.query_one("#results-delete-run", Button).disabled is False

    asyncio.run(_run())


def test_textual_analyze_tab_marks_a_running_job() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._refresh_view()
            await pilot.pause()

            analyze_tab = app_instance.query_one("#nav-tab-analyze")
            assert str(analyze_tab.renderable) == "Analyze *"
            assert analyze_tab.has_class("nav-tab-running") is True

            app_instance._busy = False
            app_instance._refresh_view()
            await pilot.pause()

            assert str(analyze_tab.renderable) == "Analyze"
            assert analyze_tab.has_class("nav-tab-running") is False

    asyncio.run(_run())


def test_textual_mutating_setting_buttons_are_disabled_while_busy() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        prompted: list[object] = []

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance.action_show_setup()
            await pilot.pause()
            app_instance._show_advanced = True
            app_instance._refresh_view()
            app_instance._busy = True
            app_instance._refresh_shell_state()
            await pilot.pause()

            analysis_buttons = [
                button for button in app_instance.query(Button) if (button.id or "").startswith("setup-edit-analysis-")
            ]
            assert analysis_buttons
            assert all(button.disabled for button in analysis_buttons)

            app_instance._prompt_analysis_setting = lambda spec: prompted.append(spec)
            assert app_instance._handle_analysis_setting_button(analysis_buttons[0].id or "") is True
            assert prompted == []

            app_instance.action_show_settings()
            await pilot.pause()
            app_instance._refresh_shell_state()
            await pilot.pause()

            ceiling_buttons = [
                button
                for button in app_instance.query(Button)
                if (button.id or "").startswith("settings-edit-ceiling-")
            ]
            assert ceiling_buttons
            assert all(button.disabled for button in ceiling_buttons)

    asyncio.run(_run())


def test_textual_view_switch_keeps_the_active_job_action_while_busy() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._set_active_action("action-analyze")

            app_instance._activate_view("results")
            await pilot.pause()

            assert app_instance._active_job_action_id == "action-analyze"

            app_instance._busy = False
            app_instance._activate_view("analyze")
            await pilot.pause()

            assert app_instance._active_job_action_id is None

    asyncio.run(_run())


def test_textual_finish_action_reports_a_cancelled_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_reset_analysis_progress", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    app_instance._busy = True
    app_instance._active_job_label = "Run selected analyzers"
    app_instance._active_job_started_at = time.monotonic() - 5
    app_instance._cancel_requested = True

    app_instance._finish_action()

    assert app_instance._cancel_requested is False
    assert app_instance._status_message == "Run selected analyzers cancelled after 0:05."
    assert app_instance._status_message_level == "info"


def test_textual_save_configuration_stays_blocked_while_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    saved: list[object] = []
    written: list[str] = []
    monkeypatch.setattr(
        app_textual_actions_module.config_module,
        "save_app_settings",
        lambda *_args, **_kwargs: saved.append("saved"),
    )
    monkeypatch.setattr(app_instance, "_write_output", lambda text: written.append(str(text)))
    app_instance._busy = True
    app_instance._active_view = "settings"

    app_instance.action_save_config()

    assert saved == []
    assert written == ["Another action is still running. Wait for it to finish first."]


def test_textual_persist_project_writes_only_project_owned_analysis_keys() -> None:
    app_instance = make_textual_app(
        cfg={
            "analyzed_programs_and_libraries": ["TargetA"],
            "analysis": {
                "fan_in_out_threshold": 9,
                "cyclomatic_module_threshold": 33,
                "cyclomatic_step_threshold": 12,
            },
        }
    )
    assert app_instance._project is not None
    app_instance._project.data["analysis"] = {"cyclomatic_step_threshold": 12}
    app_instance._edited_analysis_keys = set()

    assert app_instance._persist_project() is True

    saved = load_project(app_instance._project.path)
    assert saved.data["analysis"] == {"cyclomatic_step_threshold": 12}


def test_textual_persist_project_adds_an_explicitly_edited_analysis_key() -> None:
    app_instance = make_textual_app(
        cfg={
            "analyzed_programs_and_libraries": ["TargetA"],
            "analysis": {
                "fan_in_out_threshold": 9,
                "cyclomatic_step_threshold": 12,
            },
        }
    )
    assert app_instance._project is not None
    app_instance._project.data["analysis"] = {"cyclomatic_step_threshold": 12}
    app_instance._edited_analysis_keys = {"fan_in_out_threshold"}

    assert app_instance._persist_project() is True

    saved = load_project(app_instance._project.path)
    assert saved.data["analysis"] == {
        "cyclomatic_step_threshold": 12,
        "fan_in_out_threshold": 9,
    }
