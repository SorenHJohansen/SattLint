# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Opening configurations with warm, missing, stale, and unavailable report caches."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, cast

import pytest
from textual.widgets import Button

from sattlint import cache as cache_module
from sattlint.application import prewarm as prewarm_application
from sattlint.application.cancellation import AnalysisCancellation
from sattlint.config.types import ConfigDict
from sattlint.project.io import init_project, load_project, save_project
from sattlint.project.targets import TargetScan
from sattlint.ui import SattLintTextualApp
from sattlint.ui import _app_textual_actions as actions_module
from sattlint.ui import _app_textual_plugins as plugins_module
from sattlint.ui import _app_textual_progress as progress_module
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
            assert app_instance._busy is False
            assert app_instance._prewarm_coordinator.is_running
            assert len(app_instance.screen_stack) == 1
            app_instance.action_show_setup()
            await pilot.pause()
            assert "Prewarming analysis reports for 1 target(s)..." not in _output_text(app_instance)

            release_prewarm.set()
            await asyncio.to_thread(prewarm_finished.wait, 5)
            await asyncio.to_thread(app_instance._prewarm_coordinator.wait_idle, 5)
            await pilot.pause()

            assert app_instance._status_message != "Analysis cache prewarmed."
            assert "Loading TargetA... (1/1)" not in _output_text(app_instance)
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


def test_adding_a_target_schedules_prewarm_immediately(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path, targets=(), analyzers=("variables",))
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "TargetB.s").write_text("", encoding="utf-8")
    project = load_project(project_file)
    project.data["program_dir"] = str(program_dir)
    project.data["mode"] = "draft"
    save_project(project.path, project.data)
    probe_done = threading.Event()
    prewarm_done = threading.Event()
    probe_calls: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    prewarm_calls: list[tuple[str, ...]] = []

    def probe(cfg: ConfigDict, selected_keys: tuple[str, ...]) -> bool:
        targets = tuple(str(value) for value in cfg.get("analyzed_programs_and_libraries", ()))
        probe_calls.append((targets, tuple(selected_keys)))
        probe_done.set()
        return True

    def prewarm(
        _cfg: ConfigDict,
        selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None,
    ) -> bool:
        del emit_output_fn
        prewarm_calls.append(tuple(selected_keys))
        prewarm_done.set()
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
            assert probe_calls == []
            app_instance._add_selected_setup_target("TargetB")
            await asyncio.to_thread(probe_done.wait, 5)
            await asyncio.to_thread(prewarm_done.wait, 5)
            await asyncio.to_thread(app_instance._prewarm_coordinator.wait_idle, 5)
            await pilot.pause()

            assert probe_calls == [(("TargetB",), ("variables",))]
            assert prewarm_calls == [("variables",)]
            assert app_instance._status_message != "Analysis cache prewarmed."

    asyncio.run(_run())


def test_successful_app_settings_change_reschedules_prewarm(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    prewarm_calls: list[int] = []
    restarted = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        return True

    def prewarm(
        _cfg: object,
        _selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> bool:
        del emit_output_fn, cancellation
        prewarm_calls.append(1)
        if len(prewarm_calls) > 1:
            restarted.set()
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
            await _wait_until(lambda: len(prewarm_calls) == 1 and not app_instance._busy, pilot)
            app_instance._mark_settings_changed("Updated debug logging.")
            await asyncio.to_thread(restarted.wait, 5)
            await _wait_until(lambda: not app_instance._busy, pilot)

            assert prewarm_calls == [1, 1]

    asyncio.run(_run())


def test_failed_project_save_does_not_schedule_prewarm(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_save(*_args: object, **_kwargs: object) -> None:
        raise OSError("read-only configuration")

    def fail_probe(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("a failed save must not probe prewarm")

    app_instance = make_textual_app(
        cfg=_project_config(debug=False),
        project=True,
        probe_report_cache_fn=fail_probe,
        prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
    )
    scheduled: list[bool] = []
    app_instance._schedule_project_prewarm = lambda: scheduled.append(True)
    monkeypatch.setattr(actions_module, "_save_slproj", fail_save)
    generation_before = app_instance._project_generation

    assert app_instance._persist_project(report_errors=False) is False
    assert scheduled == []
    assert app_instance._project_generation == generation_before


def test_plugin_restart_required_suppresses_prewarm_scheduling() -> None:
    def fail_probe(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("restart-required plugin state must not probe prewarm")

    app_instance = make_textual_app(
        cfg=_project_config(debug=False),
        project=True,
        probe_report_cache_fn=fail_probe,
        prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
    )
    app_instance._plugins_restart_required = True

    assert app_instance._persist_project(report_errors=False) is True
    app_instance._schedule_project_prewarm()


def test_failed_or_cancelled_ast_refresh_does_not_schedule_prewarm() -> None:
    app_instance = make_textual_app(project=True)
    scheduled: list[bool] = []
    app_instance._schedule_project_prewarm = lambda: scheduled.append(True)

    app_instance._active_job_action_id = "action-refresh-ast"
    app_instance._busy = True
    app_instance._finish_action(failed=True)

    app_instance._active_job_action_id = "action-refresh-ast"
    app_instance._busy = True
    app_instance._cancel_requested = True
    app_instance._finish_action()

    app_instance._active_job_action_id = "action-refresh-ast"
    app_instance._busy = True
    app_instance._finish_action()

    assert scheduled == [True]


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


def test_open_moves_target_scan_and_run_history_off_the_ui_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_file = _saved_project(tmp_path)
    scan_started = threading.Event()
    scan_release = threading.Event()
    list_started = threading.Event()
    list_release = threading.Event()

    def blocking_scan(_cfg: object) -> TargetScan:
        scan_started.set()
        assert scan_release.wait(5)
        return TargetScan(warnings=["scan warning"])

    def blocking_list_runs(**_kwargs: str) -> tuple[object, ...]:
        list_started.set()
        assert list_release.wait(5)
        return ()

    monkeypatch.setattr(actions_module, "scan_project_targets", blocking_scan)
    monkeypatch.setattr(progress_module, "list_runs", blocking_list_runs)

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=None,
            prewarm_report_cache_fn=None,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            started = time.monotonic()
            assert app_instance._load_configuration_path(project_file) is True
            assert time.monotonic() - started < 1.0
            await asyncio.to_thread(scan_started.wait, 5)
            assert app_instance._project_scan_warnings == ()
            scan_release.set()
            await asyncio.to_thread(list_started.wait, 5)
            list_release.set()
            await _wait_until(lambda: bool(app_instance._project_scan_warnings), pilot)
            assert app_instance._project_scan_warnings == ("scan warning",)
            assert "Warning: scan warning" in _output_text(app_instance)
            assert app_instance._project_generation == 1

    asyncio.run(_run())


def test_generation_change_ignores_a_stale_probe_result(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_started = threading.Event()
    probe_release = threading.Event()
    probe_finished = threading.Event()
    prewarm_calls: list[int] = []

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_started.set()
        assert probe_release.wait(5)
        probe_finished.set()
        return True

    def prewarm(*_args: object, **_kwargs: object) -> bool:
        prewarm_calls.append(1)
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
            await asyncio.to_thread(probe_started.wait, 5)
            token_before = app_instance._prewarm_coordinator.token
            app_instance._advance_project_generation()
            assert app_instance._prewarm_coordinator.token != token_before
            probe_release.set()
            await asyncio.to_thread(probe_finished.wait, 5)
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert prewarm_calls == []

    asyncio.run(_run())


def test_generation_change_cancels_an_active_prewarm(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    prewarm_started = threading.Event()
    prewarm_cancelled = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        return True

    def prewarm(
        _cfg: object,
        _selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> bool:
        del emit_output_fn
        assert cancellation is not None
        prewarm_started.set()
        while not cancellation.cancelled:
            time.sleep(0.005)
        prewarm_cancelled.set()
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
            await asyncio.to_thread(prewarm_started.wait, 5)
            assert app_instance._prewarm_coordinator.is_running
            assert app_instance._busy is False
            app_instance._advance_project_generation()
            await asyncio.to_thread(prewarm_cancelled.wait, 5)
            await asyncio.to_thread(app_instance._prewarm_coordinator.wait_idle, 5)

    asyncio.run(_run())


def test_configuration_and_plugin_changes_advance_the_generation(
    tmp_path: Path,
) -> None:
    project_file = _saved_project(tmp_path)

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=None,
            prewarm_report_cache_fn=None,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            opened_generation = app_instance._project_generation
            assert app_instance._persist_project() is True
            assert app_instance._project_generation == opened_generation + 1
            app_instance._mark_settings_changed("updated run history")
            assert app_instance._project_generation == opened_generation + 2
            app_instance.push_screen = lambda *_args, **_kwargs: None
            plugins_module._plugins_install_finished(
                app_instance,
                cast(
                    plugins_module._PluginInstallModalResult,
                    SimpleNamespace(
                        ok=True,
                        title="Installed",
                        message="Installed",
                        output="",
                        outcome=SimpleNamespace(
                            distribution_key="demo",
                            result=SimpleNamespace(cancelled=False),
                            changed_environment=True,
                        ),
                        environment_changed=True,
                        status_message="Installed",
                    ),
                ),
            )
            assert app_instance._project_generation == opened_generation + 3

    asyncio.run(_run())


def test_analyze_starting_during_prewarm_cancels_prewarm_and_proceeds(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    prewarm_started = threading.Event()
    order: list[str] = []
    analysis_finished = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        return True

    def prewarm(
        _cfg: object,
        _selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> bool:
        del emit_output_fn
        assert cancellation is not None
        prewarm_started.set()
        while not cancellation.cancelled:
            time.sleep(0.005)
        order.append("prewarm-cancelled")
        return False

    def run_checks(
        _cfg: object,
        _keys: list[str],
        *,
        project_path: str = "",
        emit_output: Callable[[str], None] | None = None,
        progress: object = None,
        report_detail: str = "summary",
        cancellation: AnalysisCancellation | None = None,
    ) -> SimpleNamespace:
        del project_path, emit_output, progress, report_detail, cancellation
        order.append("analyze")
        analysis_finished.set()
        return SimpleNamespace(failures=(), analyzer_failures=(), cancelled=False, run_id="")

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
            analysis_handlers={"run_checks_result": run_checks},
        )
        app_instance._finish_analysis_run = lambda _result: None
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(prewarm_started.wait, 5)
            app_instance._run_selected_analyzers()
            await asyncio.to_thread(analysis_finished.wait, 5)
            await _wait_until(lambda: not app_instance._busy, pilot)
            assert order == ["prewarm-cancelled", "analyze"]
            assert app_instance._status_message != (
                "Analysis cache prewarm reported issues. You can continue; reports rebuild on demand."
            )

    asyncio.run(_run())


def test_project_metadata_guards_schedule_and_unmounted_ui(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._schedule_project_metadata()
    token = app_instance._prewarm_coordinator.token
    app_instance._apply_project_metadata(token, ("warning",), ("error",), (), None, None)
    assert app_instance._project_scan_warnings == ("warning",)
    app_instance._advance_project_generation()
    app_instance._apply_project_metadata(token, ("stale",), (), (), None, None)
    assert app_instance._project_scan_warnings == ("warning",)

    busy = make_textual_app(project=True)
    coordinator = busy._prewarm_coordinator
    token = coordinator.token
    cancellation = AnalysisCancellation()
    assert coordinator.begin_job(token, cancellation)
    assert coordinator.is_running

    cancel_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        coordinator,
        "cancel_active",
        lambda **kwargs: cancel_calls.append(kwargs) or True,
    )
    written: list[str] = []
    monkeypatch.setattr(busy, "_write_output", written.append)

    busy._busy = True
    busy._start_action("Run selected analyses", lambda: None, action_id="action-analyze")
    assert cancel_calls == [{"wait": False}]
    assert written == ["Another action is still running. Wait for it to finish first."]
    coordinator.finish_job(cancellation)


def test_prewarm_action_guards_stale_tokens_and_cancelled_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(
        project=True,
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        get_enabled_analyzers_fn=_enabled_analyzers,
        prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
    )
    captured: list[Callable[[], None]] = []

    def capture_thread(work: Callable[[], None], *, label: str, action_id: str) -> None:
        del label, action_id
        captured.append(work)

    monkeypatch.setattr(app_instance, "_start_action_thread", capture_thread)
    token = app_instance._prewarm_coordinator.token
    app_instance._start_project_prewarm_action(
        app_instance._project_path,
        typed_cfg({"debug": False, "analyzed_programs_and_libraries": ["TargetA"]}),
        ("variables",),
        token,
    )
    assert len(captured) == 1
    stale_action = captured[0]
    app_instance._advance_project_generation()
    stale_action()
    assert not app_instance._prewarm_coordinator.is_running

    captured.clear()
    new_token = app_instance._prewarm_coordinator.token
    app_instance._start_project_prewarm_action(
        app_instance._project_path,
        typed_cfg({"debug": False, "analyzed_programs_and_libraries": ["TargetA"]}),
        ("variables",),
        new_token,
    )
    assert len(captured) == 1
    active_action = captured[0]
    coordinator = app_instance._prewarm_coordinator
    original_writer = coordinator.cache_writer

    @contextmanager
    def cancelling_writer() -> Generator[None]:
        app_instance._advance_project_generation()
        with original_writer():
            yield

    monkeypatch.setattr(coordinator, "cache_writer", cancelling_writer)
    active_action()
    assert not coordinator.is_running


def test_prewarm_probe_skips_work_when_generation_changed_before_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_file = _saved_project(tmp_path)
    probe_calls: list[tuple[str, ...]] = []

    def probe(_cfg: object, selected_keys: tuple[str, ...]) -> bool:
        probe_calls.append(tuple(selected_keys))
        return True

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=lambda *_args, **_kwargs: True,
        )
        coordinator = app_instance._prewarm_coordinator
        original_writer = coordinator.cache_writer

        @contextmanager
        def advancing_writer() -> Generator[None]:
            app_instance._advance_project_generation()
            with original_writer():
                yield

        monkeypatch.setattr(coordinator, "cache_writer", advancing_writer)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert probe_calls == []

    asyncio.run(_run())


def test_refresh_ast_cache_during_prewarm_cancels_prewarm_and_runs(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    prewarm_started = threading.Event()
    order: list[str] = []
    probe_calls: list[int] = []

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_calls.append(1)
        return len(probe_calls) == 1

    def prewarm(
        _cfg: object,
        _selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> bool:
        del emit_output_fn
        assert cancellation is not None
        prewarm_started.set()
        while not cancellation.cancelled:
            time.sleep(0.005)
        order.append("prewarm-cancelled")
        return False

    def refresh(_cfg: ConfigDict, *, emit_output_fn: Callable[[str], None] | None) -> bool:
        del emit_output_fn
        order.append("refresh")
        return True

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
            refresh_ast_cache_fn=refresh,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await asyncio.to_thread(prewarm_started.wait, 5)
            app_instance._refresh_ast_cache_action()
            await _wait_until(
                lambda: order == ["prewarm-cancelled", "refresh"] and len(probe_calls) >= 2 and not app_instance._busy,
                pilot,
            )
            assert order == ["prewarm-cancelled", "refresh"]
            assert probe_calls == [1, 1]
            assert app_instance._status_message == "Parser AST cache refreshed."
            assert app_instance._status_message_level == "success"

    asyncio.run(_run())


def test_refresh_ast_cache_restarts_a_stale_report_prewarm_after_finishing(tmp_path: Path) -> None:
    project_file = _saved_project(tmp_path)
    probe_calls: list[int] = []
    prewarm_calls: list[str] = []
    refreshed = threading.Event()
    restarted = threading.Event()

    def probe(_cfg: object, _selected_keys: tuple[str, ...]) -> bool:
        probe_calls.append(1)
        return True

    def prewarm(
        _cfg: object,
        _selected_keys: tuple[str, ...],
        *,
        emit_output_fn: Callable[[str], None] | None = None,
        cancellation: AnalysisCancellation | None = None,
    ) -> bool:
        del emit_output_fn, cancellation
        prewarm_calls.append("prewarm")
        if len(prewarm_calls) > 1:
            restarted.set()
        return True

    def refresh(_cfg: ConfigDict, *, emit_output_fn: Callable[[str], None] | None) -> bool:
        del emit_output_fn
        refreshed.set()
        return True

    async def _run() -> None:
        app_instance = make_textual_app(
            project=False,
            get_enabled_analyzers_fn=_enabled_analyzers,
            probe_report_cache_fn=probe,
            prewarm_report_cache_fn=prewarm,
            refresh_ast_cache_fn=refresh,
        )
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance._load_configuration_path(project_file) is True
            await _wait_until(lambda: len(prewarm_calls) == 1 and not app_instance._busy, pilot)
            app_instance._refresh_ast_cache_action()
            await asyncio.to_thread(refreshed.wait, 5)
            await asyncio.to_thread(restarted.wait, 5)
            await _wait_until(lambda: not app_instance._busy, pilot)
            assert prewarm_calls == ["prewarm", "prewarm"]
            assert len(probe_calls) >= 2

    asyncio.run(_run())
