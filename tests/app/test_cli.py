# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
"""CLI behavior tests for SattLint startup and interactive routing.

No-argument startup launches the Textual TUI. Non-empty argv is routed to the
headless CLI; these tests cover that routing boundary and the interactive
launch path. Headless command behavior lives in ``test_cli_headless.py``.
"""

import os
import runpy
import sys
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

import sattlint
from sattlint.__version__ import __version__ as package_version
from sattlint.application.checks import ChecksRunResult
from sattlint.cli import menu as cli_menu_module
from sattlint.cli import startup as startup_application
from sattlint.config import DEFAULT_CONFIG
from sattlint.config._narrow import is_str_keyed_dict
from sattlint.config.types import ConfigDict
from sattlint.core import terminal as terminal_module


def _debug_config(debug: bool) -> ConfigDict:
    """A complete config table whose only varied knob is the debug flag."""
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["debug"] = debug
    return cfg


def _incremented(value: object) -> int:
    assert isinstance(value, int)
    return value + 1


def test_startup_main_routes_cli_argv_to_run_cli() -> None:
    seen: dict[str, object] = {}

    exit_code = startup_application.main(
        ["analyze", "--check", "variables"],
        run_cli_fn=lambda argv: seen.update({"argv": argv}) or 13,
        load_config_fn=lambda _path: pytest.fail("load_config should not run for CLI argv"),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop should not run for CLI argv"),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 13
    assert seen == {"argv": ["analyze", "--check", "variables"]}


def test_startup_main_configures_logging_for_the_interactive_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured: list[str] = []
    monkeypatch.setattr(startup_application, "configure_logging", lambda: configured.append("configured"))

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for plain interactive startup"),
        load_config_fn=lambda _path: (_debug_config(debug=False), False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: "textual",
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: None,
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert configured == ["configured"]


def test_startup_main_defaults_plain_interactive_session_to_textual() -> None:
    seen: dict[str, object] = {}
    # The table stays partial: the test pins that startup passes it through as-is.
    cfg = cast(ConfigDict, {"debug": False})

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for plain interactive startup"),
        load_config_fn=lambda _path: (cfg, False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda local_cfg: seen.update({"apply_debug_cfg": dict(local_cfg)}),
        resolve_interactive_ui_mode_fn=lambda _cfg, override: seen.update({"resolved_override": override}) or "textual",
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda local_cfg, **kwargs: seen.update(
            {"main_loop_cfg": dict(local_cfg), "main_loop_kwargs": kwargs}
        ),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert seen["apply_debug_cfg"] == {"debug": False}
    assert seen["resolved_override"] is None
    assert seen["main_loop_cfg"] == {"debug": False}
    main_loop_kwargs = seen["main_loop_kwargs"]
    assert is_str_keyed_dict(main_loop_kwargs)
    assert main_loop_kwargs["config_path"] == Path("config.toml")
    assert main_loop_kwargs["quit_app_error"] is RuntimeError


def test_startup_main_textual_launch_skips_terminal_preflight_for_targets() -> None:
    seen: dict[str, object] = {}
    # The table stays partial: the test pins that startup passes it through as-is.
    cfg = cast(ConfigDict, {"debug": False})

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for plain interactive startup"),
        load_config_fn=lambda _path: (cfg, False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: "textual",
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: pytest.fail("textual startup should not pause for AST cache preflight"),
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda local_cfg, **kwargs: seen.update(
            {"main_loop_cfg": dict(local_cfg), "main_loop_kwargs": kwargs}
        ),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert seen["main_loop_cfg"] == {"debug": False}


def test_startup_main_warns_and_pauses_for_default_config() -> None:
    seen: dict[str, object] = {"paused": 0}
    cfg = _debug_config(debug=False)

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: 99,
        load_config_fn=lambda _path: (cfg, True),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda local_cfg: seen.update({"debug_cfg": local_cfg}),
        emit_output_fn=lambda message: seen.update({"message": message}),
        pause_fn=lambda: seen.update({"paused": _incremented(seen["paused"])}),
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda local_cfg, **kwargs: seen.update(
            {"main_loop_cfg": local_cfg, "main_loop_kwargs": kwargs}
        ),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert seen["debug_cfg"] is cfg
    assert seen["message"] == (
        "Warning: Default config created. Create or open a configuration before running analysis."
    )
    assert seen["paused"] == 1
    assert seen["main_loop_cfg"] is cfg
    menu_kwargs = seen["main_loop_kwargs"]
    assert is_str_keyed_dict(menu_kwargs)
    assert "choose_menu_option_fn" not in menu_kwargs
    assert "interaction" not in menu_kwargs


def test_startup_main_handles_quit_app_error() -> None:
    class QuitSignalError(Exception):
        pass

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: 99,
        load_config_fn=lambda _path: (_debug_config(debug=False), False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: (_ for _ in ()).throw(QuitSignalError()),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=QuitSignalError,
    )

    assert exit_code == 0


def test_startup_main_reports_unreadable_config_without_traceback() -> None:
    messages: list[str] = []

    def fail_load(_path: Path) -> tuple[ConfigDict, bool]:
        raise ValueError("config is malformed")

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for interactive startup"),
        load_config_fn=fail_load,
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        emit_output_fn=lambda message: messages.append(str(message)),
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("the interactive loop must not start"),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 1
    assert messages == ["Failed to load configuration from config.toml: config is malformed"]


def test_startup_main_reports_an_invalid_ui_mode_without_traceback() -> None:
    messages: list[str] = []

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for interactive startup"),
        load_config_fn=lambda _path: (_debug_config(debug=False), False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: (_ for _ in ()).throw(
            ValueError("SattLint interactive mode is Textual-only")
        ),
        emit_output_fn=lambda message: messages.append(str(message)),
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("the interactive loop must not start"),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 1
    assert messages == ["Interactive startup failed: SattLint interactive mode is Textual-only"]


def test_startup_menu_helpers_reach_owner_functions(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    cfg = _debug_config(debug=False)

    monkeypatch.setattr(
        cli_menu_module,
        "summarize_targets",
        lambda local_cfg, **kwargs: seen.update({"summarize_cfg": local_cfg, **kwargs}) or "targets",
    )
    assert startup_application.summarize_targets(cfg) == "targets"
    assert seen["summarize_cfg"] is cfg

    monkeypatch.setattr(
        cli_menu_module,
        "get_help_text",
        lambda local_cfg, **kwargs: seen.update({"help_text_cfg": local_cfg, **kwargs}) or "help-text",
    )
    assert startup_application.get_help_text(cfg) == "help-text"
    assert seen["help_text_cfg"] is cfg


def test_package_exports_version():
    assert sattlint.__version__ == package_version


def test_module_entrypoint_exits_with_cli_status(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(startup_application, "cli", lambda: 7)

    with pytest.raises(SystemExit, match="7") as exc_info:
        runpy.run_module("sattlint.__main__", run_name="__main__")

    assert exc_info.value.code == 7


def test_startup_headless_argv_never_resolves_the_config_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sattlint.config.get_config_path",
        lambda: (_ for _ in ()).throw(OSError("unwritable")),
    )

    exit_code = startup_application.main(
        ["version"],
        run_cli_fn=lambda _argv: 0,
        apply_debug_fn=lambda _cfg: None,
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop should not run for CLI argv"),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0


def test_startup_clear_screen_uses_the_terminal_primitives_without_a_textual_interaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setattr(startup_application, "_ui_textual_menu_interaction", lambda: None)
    monkeypatch.setattr("sattlint.core.terminal.clear_screen", lambda **kwargs: seen.update(kwargs))

    startup_application.clear_screen()

    assert seen["os_module"] is os
    assert seen["sys_module"] is sys
    assert seen["clear_windows_console"] is terminal_module.clear_windows_console


def test_startup_interaction_helpers_fall_back_to_the_core_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(startup_application, "_ui_textual_menu_interaction", lambda: None)
    monkeypatch.setattr("sattlint.core.interaction.pause", lambda: calls.append(("pause",)))
    monkeypatch.setattr("sattlint.core.interaction.confirm", lambda msg: calls.append(("confirm", msg)) or True)
    monkeypatch.setattr(
        "sattlint.core.interaction.prompt",
        lambda msg, default=None: calls.append(("prompt", msg, default)) or "answer",
    )

    startup_application.pause()
    confirmed = startup_application.confirm("Continue?")
    answer = startup_application.prompt("Name?", "demo")

    assert confirmed is True
    assert answer == "answer"
    assert calls == [("pause",), ("confirm", "Continue?"), ("prompt", "Name?", "demo")]


def test_startup_config_debug_and_output_helpers_delegate_to_their_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _debug_config(debug=True)
    config_path = Path("config.toml")
    seen: dict[str, object] = {}
    monkeypatch.setattr("sattlint.config.load_config", lambda path: seen.update({"loaded": path}) or (cfg, True))
    monkeypatch.setattr("sattlint.config.save_config", lambda path, value: seen.update({"saved": (path, value)}))
    monkeypatch.setattr("sattlint.core.logging.apply_debug", lambda value: seen.update({"debug": value}))
    monkeypatch.setattr(
        "sattlint.console.print_output",
        lambda *objects, **kwargs: seen.update({"printed": (objects, kwargs)}),
    )

    assert startup_application.load_config(config_path) == (cfg, True)
    startup_application.save_config(config_path, cfg)
    startup_application.apply_debug(cfg)
    startup_application.emit_output("line", sep="|", end="", file=None, flush=True)

    assert seen["loaded"] == config_path
    assert seen["saved"] == (config_path, cfg)
    assert seen["debug"] is cfg
    assert seen["printed"] == (("line",), {"sep": "|", "end": "", "file": None, "flush": True})


def test_startup_subprocess_checks_helper_forwards_the_run_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = ChecksRunResult(output_lines=("sentinel",))
    seen: dict[str, object] = {}

    def fake_run(
        cfg: ConfigDict,
        keys: Sequence[str],
        *,
        project_path: str = "",
        emit_output: object = None,
        progress: object = None,
        cancellation: object = None,
    ) -> ChecksRunResult:
        seen.update(
            {
                "cfg": cfg,
                "keys": list(keys),
                "project_path": project_path,
                "emit_output": emit_output,
                "progress": progress,
                "cancellation": cancellation,
            }
        )
        return sentinel

    monkeypatch.setattr(
        "sattlint.application.subprocess_analysis.run_checks_result_in_subprocess",
        fake_run,
    )
    cfg = _debug_config(debug=False)

    result = startup_application._run_checks_result_in_subprocess(cfg, ["variables"], project_path="app.slproj")

    assert result is sentinel
    assert seen == {
        "cfg": cfg,
        "keys": ["variables"],
        "project_path": "app.slproj",
        "emit_output": None,
        "progress": None,
        "cancellation": None,
    }


def test_startup_run_cli_delegates_to_the_entry_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sattlint.cli.entry.run_cli", lambda argv: 9 if argv == ["analyzers", "list"] else 0)

    assert startup_application._run_cli(["analyzers", "list"]) == 9


def test_startup_cli_reads_process_argv_only_when_no_arguments_are_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(startup_application, "main", lambda argv: seen.append(argv) or 4)
    monkeypatch.setattr(sys, "argv", ["sattlint", "analyzers", "list"])

    assert startup_application.cli(None) == 4
    assert startup_application.cli(["show", "f_1"]) == 4
    assert seen == [["analyzers", "list"], ["show", "f_1"]]


def test_startup_main_fills_in_the_default_pause_debug_and_loop_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _debug_config(debug=False)
    seen: dict[str, object] = {}
    monkeypatch.setattr(startup_application, "pause", lambda: seen.update({"paused": True}))
    monkeypatch.setattr(startup_application, "apply_debug", lambda value: seen.update({"debug_cfg": value}))
    monkeypatch.setattr(
        startup_application,
        "run_interactive_session",
        lambda value, **kwargs: seen.update({"loop_cfg": value, "loop_kwargs": kwargs}),
    )

    exit_code = startup_application.main(
        None,
        load_config_fn=lambda _path: (cfg, True),
        config_path=Path("config.toml"),
        resolve_interactive_ui_mode_fn=lambda _cfg, _override: "textual",
        emit_output_fn=lambda *_args: None,
        is_interactive_fn=lambda: True,
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert seen["paused"] is True
    assert seen["debug_cfg"] is cfg
    assert seen["loop_cfg"] is cfg
    loop_kwargs = seen["loop_kwargs"]
    assert is_str_keyed_dict(loop_kwargs)
    assert loop_kwargs["config_path"] == Path("config.toml")


def test_startup_main_skips_ui_mode_resolution_when_no_resolver_is_injected() -> None:
    cfg = _debug_config(debug=False)
    seen: dict[str, object] = {}

    exit_code = startup_application.main(
        None,
        run_cli_fn=lambda _argv: pytest.fail("run_cli should not run for interactive startup"),
        load_config_fn=lambda _path: (cfg, False),
        config_path=Path("config.toml"),
        apply_debug_fn=lambda _cfg: None,
        resolve_interactive_ui_mode_fn=None,
        emit_output_fn=lambda *_args: None,
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda value, **kwargs: seen.update({"loop_cfg": value, "loop_kwargs": kwargs}),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 0
    assert seen["loop_cfg"] is cfg


def test_startup_reports_an_unresolvable_config_directory_as_a_user_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sattlint.config.get_config_path",
        lambda: (_ for _ in ()).throw(OSError("unwritable")),
    )
    messages: list[str] = []

    exit_code = startup_application.main(
        [],
        apply_debug_fn=lambda _cfg: None,
        emit_output_fn=lambda *args: messages.append(str(args[0])),
        pause_fn=lambda: None,
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: pytest.fail("interactive loop should not run"),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        quit_app_error=RuntimeError,
    )

    assert exit_code == 2
    assert messages == ["Failed to resolve the configuration directory: unwritable"]
