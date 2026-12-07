# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false
"""Shell startup behavior outside the mounted app: bridge wiring."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from textual.css.query import NoMatches

from sattlint import ui as app_textual
from sattlint.application.update_check import UpdateStatus
from sattlint.ui import _app_textual_app as app_textual_app_module
from tests.helpers.app_textual_support import make_textual_app, typed_cfg


def test_run_textual_shell_runs_without_menu_interaction_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class FakeMainApp:
        def __init__(self, **kwargs: object) -> None:
            seen.update(kwargs)

        def call_from_thread(self, callback: Callable[[object], None], request: object) -> None:
            callback(request)

        def run(self) -> None:
            seen["main-run"] = True

    monkeypatch.setattr(app_textual_app_module, "SattLintTextualApp", FakeMainApp)

    app_textual.run_textual_shell(
        typed_cfg({"debug": False}),
        summarize_targets_fn=lambda _cfg: "",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )

    assert seen["main-run"] is True
    assert seen["config_path"] is None


def test_start_update_check_runs_the_worker_and_reports_the_advisory(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({"updates": {"enabled": True}}),
        summarize_targets_fn=lambda _cfg: "",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    messages: list[str] = []
    app_instance._write_output = messages.append
    app_instance._call_on_ui = lambda callback, *args: callback(*args)
    app_instance._refresh_view = lambda: None
    status = UpdateStatus("2026.12.1", "2026.12.2", 1.0, True)

    class _Thread:
        def __init__(self, *, target: Callable[[], None], name: str, daemon: bool) -> None:
            self._target = target
            assert name
            assert daemon is True

        def start(self) -> None:
            self._target()

    monkeypatch.setattr(app_textual_app_module.threading, "Thread", _Thread)
    monkeypatch.setattr(app_textual_app_module, "check_for_update", lambda **_kwargs: status)

    app_instance._start_update_check()

    assert messages == [status.advisory]


def test_apply_update_status_without_an_advisory_and_width_class(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({}),
        summarize_targets_fn=lambda _cfg: "",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    messages: list[str] = []
    app_instance._write_output = messages.append
    app_instance._refresh_view = lambda: None

    app_instance._apply_update_status(None)
    assert app_instance._update_status is None
    assert messages == []

    class _Browser:
        def __init__(self) -> None:
            self.classes: list[bool] = []

        def set_class(self, value: bool, name: str) -> None:
            assert name == "narrow"
            self.classes.append(value)

    browser = _Browser()
    monkeypatch.setattr(app_instance, "query_one", lambda *_args, **_kwargs: browser)
    app_instance._refresh_settings_width_class(80)
    app_instance._refresh_settings_width_class(140)
    assert browser.classes == [True, False]

    def _missing(*_args: object, **_kwargs: object) -> object:
        raise NoMatches("missing")

    monkeypatch.setattr(app_instance, "query_one", _missing)
    app_instance._refresh_settings_width_class(80)


def test_on_mount_starts_the_update_check_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        started: list[bool] = []
        monkeypatch.setattr(app_textual_app_module, "update_checks_disabled", lambda: False)
        monkeypatch.setattr(app_instance, "_start_update_check", lambda **_kwargs: started.append(True))

        async with app_instance.run_test() as pilot:
            await pilot.pause()

        assert started == [True]

    asyncio.run(_run())
