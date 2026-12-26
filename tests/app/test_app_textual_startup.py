# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Startup wiring, interaction bridge, and shell title behavior."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from sattlint import ui as app_textual
from sattlint.analyzers.framework import AnalyzerSpec
from sattlint.application import analyze as analyze_application
from sattlint.application import prewarm as prewarm_application
from sattlint.cli import interaction as cli_interaction
from sattlint.cli import startup as app
from sattlint.cli.interaction import MenuInteraction
from sattlint.config.types import ConfigDict
from sattlint.project.io import init_project, save_project
from sattlint.ui import _app_textual_app as app_textual_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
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


def test_textual_interaction_bridge_returns_responses() -> None:
    seen_kinds: list[str] = []

    def _submit(request: app_textual_shared_module.InteractionRequest) -> None:
        seen_kinds.append(request.kind)
        if request.kind == "menu":
            request.result_future.set_result("2")
        elif request.kind == "prompt":
            request.result_future.set_result("value")
        elif request.kind == "confirm":
            request.result_future.set_result(True)
        else:
            request.result_future.set_result(None)

    bridge = app_textual.TextualInteractionBridge(submit_request_fn=_submit)

    assert bridge.choose_menu_option("Menu", []) == "2"
    assert bridge.prompt("Name") == "value"
    assert bridge.confirm("Confirm?") is True
    bridge.pause()
    assert seen_kinds == ["menu", "prompt", "confirm"]


def test_textual_interaction_bridge_async_returns_responses() -> None:
    seen_kinds: list[str] = []

    def _submit(request: app_textual_shared_module.InteractionRequest) -> None:
        seen_kinds.append(request.kind)
        if request.kind == "menu":
            request.result_future.set_result("2")
        elif request.kind == "prompt":
            request.result_future.set_result("value")
        elif request.kind == "confirm":
            request.result_future.set_result(True)
        else:
            request.result_future.set_result(None)

    bridge = app_textual.TextualInteractionBridge(submit_request_fn=_submit)

    async def _run() -> None:
        assert await bridge.choose_menu_option_async("Menu", []) == "2"
        assert await bridge.prompt_async("Name") == "value"
        assert await bridge.confirm_async("Confirm?") is True
        await bridge.pause_async()

    asyncio.run(_run())

    assert seen_kinds == ["menu", "prompt", "confirm"]


def _menu_interaction(
    *,
    pause: Callable[[], None] | None = None,
    prompt: Callable[..., str] | None = None,
    confirm: Callable[[str], bool] | None = None,
) -> MenuInteraction:
    return MenuInteraction(
        choose_menu_option=lambda *_args, **_kwargs: "",
        prompt=prompt if prompt is not None else (lambda *_args, **_kwargs: ""),
        confirm=confirm if confirm is not None else (lambda _message: False),
        pause=pause if pause is not None else (lambda: None),
    )


def test_app_input_wrappers_use_textual_interaction_bridge() -> None:
    calls: list[tuple[str, object, object]] = []

    interaction = _menu_interaction(
        pause=lambda: calls.append(("pause", None, None)),
        prompt=lambda message, default=None: calls.append(("prompt", message, default)) or "value",
        confirm=lambda message: calls.append(("confirm", message, None)) or True,
    )

    app.set_textual_menu_interaction(interaction)
    try:
        app.pause()
        assert app.prompt("Name", "default") == "value"
        assert app.confirm("Continue?") is True
    finally:
        app.clear_textual_menu_interaction()

    assert calls == [
        ("pause", None, None),
        ("prompt", "Name", "default"),
        ("confirm", "Continue?", None),
    ]


def test_menu_interaction_bridge_round_trips_the_typed_interaction() -> None:
    interaction = _menu_interaction()

    app.set_textual_menu_interaction(interaction)
    try:
        assert cli_interaction.textual_menu_interaction() is interaction
    finally:
        app.clear_textual_menu_interaction()

    assert cli_interaction.textual_menu_interaction() is None


def test_main_clears_the_menu_interaction_bridge_after_the_shell_exits() -> None:
    interaction = _menu_interaction()
    during_run: list[MenuInteraction | None] = []

    def _run_shell(_cfg: ConfigDict, **_kwargs: object) -> None:
        app.set_textual_menu_interaction(interaction)
        during_run.append(cli_interaction.textual_menu_interaction())

    exit_code = app.main(
        [],
        is_interactive_fn=lambda: True,
        load_config_fn=lambda _path: (typed_cfg({"debug": False}), False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: "textual",
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        run_main_loop_fn=_run_shell,
    )

    assert exit_code == 0
    assert during_run == [interaction]
    assert cli_interaction.textual_menu_interaction() is None


def test_app_clear_screen_is_noop_with_textual_interaction(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_calls: list[str] = []

    monkeypatch.setattr("sattlint.core.terminal.clear_screen", lambda **_kwargs: clear_calls.append("clear"))

    app.set_textual_menu_interaction(_menu_interaction())
    try:
        app.clear_screen()
    finally:
        app.clear_textual_menu_interaction()

    assert clear_calls == []


def test_run_interactive_session_dispatches_to_textual_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def _fake_run_textual_shell(cfg: ConfigDict, **kwargs: object) -> None:
        seen.update({"cfg": cfg, **kwargs})

    def _summarize_targets(_cfg: ConfigDict) -> str:
        return "targets"

    monkeypatch.setattr(
        app_textual_module,
        "run_textual_shell",
        _fake_run_textual_shell,
    )

    try:
        app.run_interactive_session(typed_cfg({"debug": False}), summarize_targets_fn=_summarize_targets)
    finally:
        app.clear_textual_menu_interaction()

    assert seen["cfg"] == {"debug": False}
    assert "analysis_handlers" in seen
    assert isinstance(seen["analysis_handlers"], dict)
    analysis_handlers = cast(dict[str, Callable[..., object]], seen["analysis_handlers"])
    assert analysis_handlers
    assert all(callable(fn) for fn in analysis_handlers.values())
    assert seen["get_enabled_analyzers_fn"] is analyze_application.get_selectable_analyzers

    def _enabled_analyzers() -> list[AnalyzerSpec]:
        return []

    seen.clear()
    try:
        app.run_interactive_session(
            typed_cfg({"debug": False}),
            summarize_targets_fn=_summarize_targets,
            get_enabled_analyzers_fn=_enabled_analyzers,
        )
    finally:
        app.clear_textual_menu_interaction()

    assert seen["get_enabled_analyzers_fn"] is _enabled_analyzers


def test_run_textual_shell_passes_refresh_ast_cache_fn_to_app(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    events: list[tuple[str, object]] = []

    class FakeMainApp:
        def __init__(self, **kwargs: object) -> None:
            seen.update(kwargs)

        def call_from_thread(self, callback: Callable[[object], None], request: object) -> None:
            callback(request)

        def run(self) -> None:
            seen["main-run"] = True

    monkeypatch.setattr(app_textual_module, "SattLintTextualApp", FakeMainApp)

    def _refresh_ast_cache(_cfg: ConfigDict, *, emit_output_fn: object | None = None) -> bool:
        return True

    app_textual.run_textual_shell(
        typed_cfg({"debug": False}),
        refresh_ast_cache_fn=_refresh_ast_cache,
        set_textual_menu_interaction_fn=lambda interaction: events.append(("set-interaction", interaction is not None)),
        clear_textual_menu_interaction_fn=lambda: events.append(("clear-interaction", True)),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=Path("config.toml"),
        quit_app_error=RuntimeError,
    )

    assert seen["refresh_ast_cache_fn"] is _refresh_ast_cache
    assert seen["probe_report_cache_fn"] is prewarm_application.report_cache_needs_prewarm
    assert seen["prewarm_report_cache_fn"] is prewarm_application.prewarm_project_reports_in_subprocess
    assert seen["main-run"] is True
    assert any(event == "set-interaction" for event, _value in events)
    assert events[-1] == ("clear-interaction", True)


def test_run_textual_shell_passes_app_config_without_startup_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class FakeMainApp:
        def __init__(self, **kwargs: object) -> None:
            seen.update(kwargs)

        def call_from_thread(self, callback: Callable[[object], None], request: object) -> None:
            callback(request)

        def run(self) -> None:
            seen["main_run"] = True

    monkeypatch.setattr(app_textual_module, "SattLintTextualApp", FakeMainApp)

    app_textual.run_textual_shell(
        typed_cfg({"debug": False}),
        refresh_ast_cache_fn=lambda _cfg, *, emit_output_fn=None: False,
        set_textual_menu_interaction_fn=lambda _interaction: None,
        clear_textual_menu_interaction_fn=lambda: None,
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=Path("config.toml"),
        quit_app_error=RuntimeError,
    )

    assert seen["cfg"] == {"debug": False}
    assert seen["main_run"] is True
    assert "refresh_ast_cache_fn" in seen
    assert callable(seen["refresh_ast_cache_fn"])


@pytest.mark.parametrize(
    ("stdin_is_tty", "stdout_is_tty", "expected"),
    [
        (True, True, True),
        (False, True, False),
        (True, False, False),
        (False, False, False),
    ],
)
def test_interactive_terminal_available_requires_both_streams(
    monkeypatch: pytest.MonkeyPatch,
    stdin_is_tty: bool,
    stdout_is_tty: bool,
    expected: bool,
) -> None:
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: stdin_is_tty))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(isatty=lambda: stdout_is_tty))

    assert app.interactive_terminal_available() is expected


def test_interactive_terminal_available_treats_a_missing_stream_as_non_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(isatty=lambda: True))

    assert app.interactive_terminal_available() is False


def test_interactive_terminal_available_ignores_a_stream_whose_isatty_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_on_closed_stream() -> bool:
        raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=_raise_on_closed_stream))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(isatty=lambda: True))

    assert app.interactive_terminal_available() is False


@pytest.mark.parametrize(
    ("stdin_is_tty", "stdout_is_tty"),
    [
        (False, True),
        (True, False),
        (False, False),
    ],
)
def test_main_exits_two_without_starting_the_shell_on_a_piped_stream(
    monkeypatch: pytest.MonkeyPatch,
    stdin_is_tty: bool,
    stdout_is_tty: bool,
) -> None:
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: stdin_is_tty))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(isatty=lambda: stdout_is_tty))
    messages: list[str] = []

    exit_code = app.main(
        [],
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run without argv"),
        load_config_fn=lambda _path: pytest.fail("config must not load without a terminal"),
        apply_debug_fn=lambda _cfg: pytest.fail("debug setup must not run without a terminal"),
        emit_output_fn=messages.append,
        pause_fn=lambda: pytest.fail("startup must not pause without a terminal"),
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop must not start"),
    )

    assert exit_code == 2
    assert messages


def test_main_explains_the_terminal_requirement_with_usage_text() -> None:
    messages: list[str] = []

    exit_code = app.main(
        [],
        is_interactive_fn=lambda: False,
        load_config_fn=lambda _path: pytest.fail("config must not load without a terminal"),
        apply_debug_fn=lambda _cfg: pytest.fail("debug setup must not run without a terminal"),
        emit_output_fn=lambda message: messages.append(str(message)),
        pause_fn=lambda: pytest.fail("startup must not pause without a terminal"),
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop must not start"),
    )

    assert exit_code == 2
    assert len(messages) == 2
    usage_text, explanation = messages
    assert usage_text.startswith("usage: sattlint")
    assert "analyze" in usage_text
    assert "needs a terminal" in explanation
    assert "sattlint analyze --project" in explanation
    assert "\x1b" not in "".join(messages)


def test_main_still_routes_argv_to_the_headless_cli_without_a_terminal() -> None:
    seen: list[list[str]] = []

    exit_code = app.main(
        ["analyze", "--project", "demo.slproj"],
        is_interactive_fn=lambda: False,
        run_cli_fn=lambda argv: seen.append(list(argv)) or 7,
        load_config_fn=lambda _path: pytest.fail("config must not load for CLI argv"),
        apply_debug_fn=lambda _cfg: pytest.fail("debug setup must not run for CLI argv"),
        emit_output_fn=lambda *_args: pytest.fail("piped argv must not print usage"),
        pause_fn=lambda: pytest.fail("CLI argv must not pause"),
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop must not start"),
    )

    assert exit_code == 7
    assert seen == [["analyze", "--project", "demo.slproj"]]


def test_main_launches_the_shell_when_both_streams_are_terminals() -> None:
    sessions: list[dict[str, object]] = []

    exit_code = app.main(
        [],
        is_interactive_fn=lambda: True,
        load_config_fn=lambda _path: (typed_cfg({"debug": False}), False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: "textual",
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        run_main_loop_fn=lambda cfg, **kwargs: sessions.append({"cfg": cfg, **kwargs}),
    )

    assert exit_code == 0
    assert len(sessions) == 1
    assert sessions[0]["cfg"] == {"debug": False}


def test_resolve_interactive_ui_mode_rejects_non_textual_override() -> None:
    with pytest.raises(ValueError, match="Textual-only"):
        app.resolve_interactive_ui_mode(typed_cfg({}), "rich")


def test_resolve_interactive_ui_mode_defaults_to_textual_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SATTLINT_UI", raising=False)

    assert app.resolve_interactive_ui_mode(typed_cfg({}), None) == "textual"


def test_advance_menu_choice_buffer_waits_for_enter_on_ambiguous_single_digit() -> None:
    option_keys = ("2", "23", "24", "b")

    choice_buffer, resolved = app_textual.advance_menu_choice_buffer("", "2", option_keys)

    assert choice_buffer == "2"
    assert resolved is None


def test_advance_menu_choice_buffer_resolves_unique_multi_digit_choice() -> None:
    option_keys = ("2", "23", "24", "b")

    choice_buffer, resolved = app_textual.advance_menu_choice_buffer("2", "3", option_keys)

    assert choice_buffer == ""
    assert resolved == "23"


def test_interaction_ledger_text_mentions_multi_digit_entry() -> None:
    request = app_textual_shared_module.InteractionRequest(
        kind="menu",
        title="Variable issues",
        options=(app_textual_shared_module._MenuOption(key="23", label="Datatype usage analysis", description=""),),
    )

    ledger = app_textual.interaction_ledger_text(request, "2")

    assert "Type a menu key and press Enter" in ledger
    assert "Current choice: 2" in ledger


def test_resolve_shell_title_prefers_runtime_title() -> None:
    assert app_textual.resolve_shell_title("Custom title") == "Custom title"
    assert app_textual.resolve_shell_title(SimpleNamespace(title="LIRA")) == "LIRA"


def test_resolve_shell_title_falls_back_to_default_banner_title() -> None:
    assert app_textual.resolve_shell_title(None) == app_textual.DEFAULT_SHELL_TITLE
    assert app_textual.resolve_shell_title(SimpleNamespace(title="")) == app_textual.DEFAULT_SHELL_TITLE


def test_textual_app_title_defaults_to_banner_title() -> None:
    assert app_textual.SattLintTextualApp.TITLE == app_textual.DEFAULT_SHELL_TITLE


def test_textual_pause_requests_are_noop() -> None:
    seen_kinds: list[str] = []

    def _submit(request: app_textual_shared_module.InteractionRequest) -> None:
        seen_kinds.append(request.kind)
        request.result_future.set_result(None)

    bridge = app_textual.TextualInteractionBridge(submit_request_fn=_submit)

    bridge.pause()
    asyncio.run(bridge.pause_async())

    assert seen_kinds == []


def test_textual_startup_auto_opens_the_only_saved_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "only-saved"
    projects_dir.mkdir()
    project = init_project(projects_dir / "Solo.slproj")
    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", lambda: projects_dir)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            assert app_instance._project_path == project.path
            assert app_instance._status_message == f"Opened configuration: {project.path.name}"

    asyncio.run(_run())


def test_textual_startup_auto_open_does_not_refresh_the_ast_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "target-saved"
    projects_dir.mkdir()
    project = init_project(projects_dir / "Targets.slproj")
    project.data["analyzed_programs_and_libraries"] = ["TargetA"]
    save_project(project.path, project.data)
    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", lambda: projects_dir)
    refreshed: list[object] = []

    def _refresh_ast_cache(cfg: ConfigDict, *, emit_output_fn: object | None = None) -> bool:
        refreshed.append(cfg)
        return True

    async def _run() -> None:
        app_instance = make_textual_app(project=False, refresh_ast_cache_fn=_refresh_ast_cache)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            assert app_instance._project_path == project.path
            assert refreshed == []
            assert app_instance._busy is False
            assert app_instance._interaction_locked() is False
            assert len(app_instance.screen_stack) == 1

    asyncio.run(_run())


def test_textual_startup_waits_when_several_configurations_exist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "several-saved"
    projects_dir.mkdir()
    init_project(projects_dir / "Alpha.slproj")
    init_project(projects_dir / "Beta.slproj")
    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", lambda: projects_dir)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert app_instance._project is None
            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Welcome to SattLint." in output_text

    asyncio.run(_run())


def test_textual_startup_falls_back_when_the_only_configuration_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "broken-saved"
    projects_dir.mkdir()
    (projects_dir / "Broken.slproj").write_text("", encoding="utf-8")
    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", lambda: projects_dir)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert app_instance._project is None
            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Welcome to SattLint." in output_text

    asyncio.run(_run())


def test_textual_startup_continues_when_the_configuration_folder_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unreadable() -> Path:
        raise OSError("unreadable")

    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", _unreadable)

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert app_instance._project is None
            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Welcome to SattLint." in output_text

    asyncio.run(_run())
