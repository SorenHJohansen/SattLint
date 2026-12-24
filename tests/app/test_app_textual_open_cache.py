# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Opening configurations with warm, missing, stale, and unavailable report caches."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

import pytest
from textual.widgets import Button

from sattlint import cache as cache_module
from sattlint.application import prewarm as prewarm_application
from sattlint.config.types import ConfigDict
from sattlint.project.io import init_project, load_project, save_project
from sattlint.ui import SattLintTextualApp
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    typed_cfg,
)

__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def _saved_project(
    tmp_path: Path,
    *,
    targets: tuple[str, ...] = ("TargetA",),
    analyzers: tuple[str, ...] = ("variables",),
) -> Path:
    path = tmp_path / "saved" / "CacheTest.slproj"
    project = init_project(path)
    project.data["analyzed_programs_and_libraries"] = list(targets)
    project.data["analyzers"] = list(analyzers)
    save_project(project.path, project.data)
    assert load_project(path).path == path.resolve()
    return path


def _enabled_analyzers() -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            key="variables",
            name="Variable issues",
            description="Variable diagnostics.",
            category="correctness",
            scope="per-target",
        )
    ]


def _project_config(*, debug: bool) -> ConfigDict:
    return typed_cfg({"debug": debug, "analyzed_programs_and_libraries": ["TargetA"], "analyzers": ["variables"]})


class _PausePilot(Protocol):
    async def pause(self) -> None: ...


async def _wait_until(predicate: Callable[[], bool], pilot: _PausePilot, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause()
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met before the timeout")


def _output_text(app_instance: SattLintTextualApp) -> str:
    output = app_instance.query_one("#output")
    return str(getattr(output, "text", ""))


def test_warm_report_cache_open_skips_prewarm_and_keeps_the_shell_interactive(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_done = threading.Event()
    probe_calls: list[tuple[str, ...]] = []

    def probe(_cfg: object, selected_keys: tuple[str, ...]) -> bool:
        probe_calls.append(tuple(selected_keys))
        probe_done.set()
        return False

    def prewarm(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("a warm report cache must not start prewarm")

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(probe_done.wait, 5)
            await pilot.pause()
            await pilot.pause()

            assert probe_calls == [("variables",)]
            assert app_instance._busy is False
            assert app_instance._interaction_locked() is False
            assert len(app_instance.screen_stack) == 1
            assert app_instance._status_message == f"Opened configuration: {project_file.name}"

    asyncio.run(_run())


def test_stale_report_cache_prewarms_in_the_background_with_progress(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_done = threading.Event()
    prewarm_started = threading.Event()
    release_prewarm = threading.Event()
    prewarm_finished = threading.Event()
    prewarm_calls: list[tuple[str, ...]] = []

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_done.set()
        return True

    def prewarm(_cfg: object, selected_keys: tuple[str, ...], *, emit_output_fn: Callable[[str], None] | None) -> bool:
        prewarm_calls.append(tuple(selected_keys))
        assert emit_output_fn is not None
        emit_output_fn("Prewarming analysis reports for 1 target(s)...")
        prewarm_started.set()
        assert release_prewarm.wait(5)
        emit_output_fn("Loading TargetA... (1/1)")
        prewarm_finished.set()
        return True

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(probe_done.wait, 5)
            await asyncio.to_thread(prewarm_started.wait, 5)
            await pilot.pause()

            assert prewarm_calls == [("variables",)]
            assert app_instance._busy is True
            assert len(app_instance.screen_stack) == 1
            app_instance.action_show_setup()
            await pilot.pause()
            assert "Prewarming analysis reports for 1 target(s)..." in _output_text(app_instance)

            release_prewarm.set()
            await asyncio.to_thread(prewarm_finished.wait, 5)
            await _wait_until(lambda: not app_instance._busy, pilot)

            assert app_instance._status_message == "Analysis cache prewarmed."
            assert app_instance._status_message_level == "success"
            assert "Loading TargetA... (1/1)" in _output_text(app_instance)
            assert len(app_instance.screen_stack) == 1

    asyncio.run(_run())


def test_prewarm_failure_reports_a_warning_instead_of_false_success(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_done = threading.Event()
    prewarm_finished = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_done.set()
        return True

    def prewarm(_cfg: object, _selected_keys: tuple[str, ...], *, emit_output_fn: Callable[[str], None] | None) -> bool:
        assert emit_output_fn is not None
        emit_output_fn("Prewarming analysis reports for 1 target(s)...")
        prewarm_finished.set()
        return False

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(probe_done.wait, 5)
            await asyncio.to_thread(prewarm_finished.wait, 5)
            await _wait_until(lambda: not app_instance._busy, pilot)

            assert app_instance._status_message == (
                "Analysis cache prewarm reported issues. You can continue; reports rebuild on demand."
            )
            assert app_instance._status_message_level == "warning"

    asyncio.run(_run())


def test_debug_mode_open_does_not_probe_or_prewarm_the_report_cache(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_calls: list[tuple[str, ...]] = []

    def probe(_cfg: object, selected_keys: tuple[str, ...]) -> bool:
        probe_calls.append(tuple(selected_keys))
        return True

    def prewarm(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("debug mode disables the report cache and must not prewarm")

    async def _run() -> None:
        app_instance = make_textual_app(
            cfg=_project_config(debug=True),
            project=False,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            assert app_instance._cfg["debug"] is True
            await asyncio.sleep(0.05)
            await pilot.pause()

            assert probe_calls == []
            assert app_instance._busy is False
            assert app_instance._status_message == f"Opened configuration: {project_file.name}"

    asyncio.run(_run())


def test_unavailable_report_cache_open_skips_background_prewarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_file = _saved_project(tmp_path)
    monkeypatch.setattr(cache_module, "get_cache_dir_or_none", lambda: None)
    probe_done = threading.Event()
    real_probe = prewarm_application.report_cache_needs_prewarm

    def probe(cfg: ConfigDict, selected_keys: tuple[str, ...]) -> bool:
        result = real_probe(cfg, selected_keys)
        probe_done.set()
        return result

    def prewarm(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("an unavailable report cache must not start prewarm")

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(probe_done.wait, 5)
            await pilot.pause()
            await pilot.pause()

            assert app_instance._busy is False
            assert app_instance._status_message == f"Opened configuration: {project_file.name}"

    asyncio.run(_run())


def test_probe_failure_is_ignored_without_starting_prewarm(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_done = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_done.set()
        raise RuntimeError("probe failed")

    def prewarm(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("a failed probe must not start prewarm")

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(probe_done.wait, 5)
            await pilot.pause()
            await pilot.pause()

            assert app_instance._busy is False
            assert app_instance._status_message == f"Opened configuration: {project_file.name}"

    asyncio.run(_run())


def test_prewarm_scheduling_guards_missing_project_targets_and_start_state(tmp_path: Path) -> None:
    def _fail_probe(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("guarded prewarm scheduling must not probe")

    no_project = make_textual_app(
        project=False,
        probe_report_cache_fn=_fail_probe,
        prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
    )
    no_project._schedule_project_prewarm()

    no_targets = make_textual_app(
        project=True,
        cfg={"analyzed_programs_and_libraries": []},
        probe_report_cache_fn=_fail_probe,
        prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
    )
    no_targets._schedule_project_prewarm()

    direct = make_textual_app(project=True, prewarm_report_cache_fn=None)
    direct._start_project_prewarm_action(direct._project_path, _project_config(debug=False), ("variables",))


def test_setup_refresh_ast_cache_button_runs_an_explicit_refresh_with_progress(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    refresh_calls: list[ConfigDict] = []

    def refresh(cfg: ConfigDict, *, emit_output_fn: Callable[[str], None] | None) -> bool:
        refresh_calls.append(cfg)
        assert emit_output_fn is not None
        emit_output_fn("Refreshing parser AST cache for 1 target(s)...")
        emit_output_fn("Loading TargetA... (1/1)")
        return True

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            refresh_ast_cache_fn=refresh,
            probe_report_cache_fn=lambda *_args, **_kwargs: False,
            prewarm_report_cache_fn=lambda *_args, **_kwargs: False,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            button = app_instance.query_one("#setup-refresh-ast-cache", Button)
            assert str(button.label) == "Refresh AST cache"
            app_instance.on_button_pressed(Button.Pressed(button))
            await _wait_until(lambda: len(refresh_calls) == 1 and not app_instance._busy, pilot)

            assert app_instance._status_message == "Parser AST cache refreshed."
            assert app_instance._status_message_level == "success"
            assert "Refreshing parser AST cache for 1 target(s)..." in _output_text(app_instance)
            assert "Loading TargetA... (1/1)" in _output_text(app_instance)
            assert len(app_instance.screen_stack) == 1

    asyncio.run(_run())


def test_refresh_ast_cache_failure_reports_a_warning(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)

    def refresh(_cfg: ConfigDict, *, emit_output_fn: Callable[[str], None] | None) -> bool:
        assert emit_output_fn is not None
        emit_output_fn("Loading TargetA... (1/1)")
        return False

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            refresh_ast_cache_fn=refresh,
            probe_report_cache_fn=lambda *_args, **_kwargs: False,
            prewarm_report_cache_fn=lambda *_args, **_kwargs: False,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            app_instance.on_button_pressed(Button.Pressed(Button("", id="setup-refresh-ast-cache")))
            await _wait_until(lambda: not app_instance._busy, pilot)

            assert app_instance._status_message == (
                "Parser AST cache refresh reported issues. You can continue; stale entries will rebuild on demand."
            )
            assert app_instance._status_message_level == "warning"

    asyncio.run(_run())


def test_refresh_ast_cache_action_guards_missing_state_and_busy_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_refresh(_cfg: ConfigDict, *, emit_output_fn: object | None) -> bool:
        raise AssertionError("guards must stop before calling the refresh")

    no_project = make_textual_app(project=False, refresh_ast_cache_fn=fail_refresh)
    statuses: list[tuple[str, str]] = []
    monkeypatch.setattr(no_project, "set_status", lambda message, level="info": statuses.append((message, level)))
    no_project._refresh_ast_cache_action()
    assert statuses == [("Open a configuration before refreshing the parser AST cache.", "warning")]

    no_targets = make_textual_app(
        project=True,
        cfg={"analyzed_programs_and_libraries": []},
        refresh_ast_cache_fn=fail_refresh,
    )
    statuses.clear()
    monkeypatch.setattr(no_targets, "set_status", lambda message, level="info": statuses.append((message, level)))
    no_targets._refresh_ast_cache_action()
    assert statuses == [("No configured analysis targets are available for the cache refresh.", "warning")]

    busy = make_textual_app(project=True, refresh_ast_cache_fn=fail_refresh)
    busy._busy = True
    written: list[str] = []
    monkeypatch.setattr(busy, "_write_output", lambda text: written.append(str(text)))
    busy._refresh_ast_cache_action()
    assert written == ["Another action is still running. Wait for it to finish first."]

    unavailable = make_textual_app(project=True, refresh_ast_cache_fn=None)
    written.clear()
    monkeypatch.setattr(unavailable, "_write_output", lambda text: written.append(str(text)))
    unavailable._refresh_ast_cache_action()
    assert written == ["Parser AST cache refresh is unavailable in this session."]
