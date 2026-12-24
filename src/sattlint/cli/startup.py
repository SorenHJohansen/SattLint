# pyright: reportUnusedFunction=false
"""Interactive startup and menu composition for the CLI layer.

Direct replacement for the old ``application.startup`` surface, relocated
from ``application/`` to ``cli/`` as part of Phase 6 (application-layer
refactor).  This module owns the interactive startup orchestration (``main``)
and the interactive-shell dispatch helpers (:mod:`sattlint.cli.menu`), keeping
the interactive loop independent of the legacy ``app`` module.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, TextIO, TypedDict

# The interaction contract lives in the application layer. It is imported
# lazily inside the wrappers below so a light invocation (``--version`` or
# ``--help``) never loads the application package before the interactive shell
# actually needs the bridge.
if TYPE_CHECKING:
    from ..analyzers.framework import AnalyzerSpec
    from ..application.cancellation import AnalysisCancellation
    from ..application.checks import ChecksRunResult
    from ..application.interaction import MenuInteraction
    from ..config.types import ConfigDict
    from ..core.progress import ProgressCallback


def _ui_clear_textual_menu_interaction() -> None:
    from ..application.interaction import clear_textual_menu_interaction as _clear  # noqa: PLC0415

    _clear()


def _ui_set_textual_menu_interaction(interaction: MenuInteraction | None) -> None:
    from ..application.interaction import set_textual_menu_interaction as _set  # noqa: PLC0415

    _set(interaction)


def _ui_textual_menu_interaction() -> MenuInteraction | None:
    from ..application.interaction import textual_menu_interaction as _current  # noqa: PLC0415

    return _current()


def set_textual_menu_interaction(interaction: MenuInteraction | None) -> None:
    _ui_set_textual_menu_interaction(interaction)


def clear_textual_menu_interaction() -> None:
    _ui_clear_textual_menu_interaction()


def clear_screen() -> None:
    if _ui_textual_menu_interaction() is not None:
        return
    from ..core.terminal import clear_screen as core_clear_screen  # noqa: PLC0415
    from ..core.terminal import clear_windows_console as core_clear_windows_console  # noqa: PLC0415

    core_clear_screen(
        os_module=os,
        sys_module=sys,
        clear_windows_console=core_clear_windows_console,
    )


def pause() -> None:
    interaction = _ui_textual_menu_interaction()
    if interaction is not None:
        interaction.pause()
        return
    from ..core.interaction import pause as core_pause  # noqa: PLC0415

    core_pause()


def confirm(msg: str) -> bool:
    interaction = _ui_textual_menu_interaction()
    if interaction is not None:
        return bool(interaction.confirm(msg))
    from ..core.interaction import confirm as core_confirm  # noqa: PLC0415

    return core_confirm(msg)


def prompt(msg: str, default: str | None = None) -> str:
    interaction = _ui_textual_menu_interaction()
    if interaction is not None:
        return str(interaction.prompt(msg, default))
    from ..core.interaction import prompt as core_prompt  # noqa: PLC0415

    return core_prompt(msg, default)


def apply_debug(cfg: ConfigDict) -> None:
    from ..core.logging import apply_debug as _apply_debug  # noqa: PLC0415

    _apply_debug(cfg)


def configure_logging() -> None:
    from ..core.logging import configure_logging as _configure_logging  # noqa: PLC0415

    _configure_logging()


def load_config(path: Path) -> tuple[ConfigDict, bool]:
    from .. import config as config_module  # noqa: PLC0415

    return config_module.load_config(path)


def save_config(path: Path, cfg: ConfigDict) -> None:
    from .. import config as config_module  # noqa: PLC0415

    config_module.save_config(path, cfg)


def emit_output(
    *objects: object, sep: str = " ", end: str = "\n", file: TextIO | None = None, flush: bool = False
) -> None:
    from ..console import print_output  # noqa: PLC0415

    print_output(*objects, sep=sep, end=end, file=file, flush=flush)


def resolve_interactive_ui_mode(cfg: ConfigDict, override_ui_mode: str | None = None) -> str:
    del cfg
    requested_ui = override_ui_mode or os.environ.get("SATTLINT_UI")
    if requested_ui is not None and requested_ui.strip().casefold() not in {"", "textual"}:
        raise ValueError("SattLint interactive mode is Textual-only; SATTLINT_UI must be 'textual'.")
    return "textual"


def _run_checks_result_in_subprocess(
    cfg: ConfigDict,
    selected_keys: list[str],
    *,
    project_path: str = "",
    emit_output: Callable[[str], None] | None = None,
    progress: ProgressCallback | None = None,
    cancellation: AnalysisCancellation | None = None,
) -> ChecksRunResult:
    """Keep the interactive app off the analysis heap.

    An in-process run leaves its parsed project graphs and analyzer indexes in
    the CPython arenas long after the findings are stored. The child process
    exits when the run is saved, and the app loads the run record instead.
    """
    from ..application.subprocess_analysis import run_checks_result_in_subprocess  # noqa: PLC0415

    return run_checks_result_in_subprocess(
        cfg,
        selected_keys,
        project_path=project_path,
        emit_output=emit_output,
        progress=progress,
        cancellation=cancellation,
    )


def analysis_handler_fns() -> dict[str, Callable[..., object]]:
    from ..application import analyze as analyze_application  # noqa: PLC0415
    from ..application import change_review as change_review_application  # noqa: PLC0415

    return {
        "_run_checks": analyze_application.run_checks,
        "run_checks_result": _run_checks_result_in_subprocess,
        "generate_change_review": change_review_application.generate_change_review,
        "run_change_review": change_review_application.run_change_review,
    }


class _MainLoopOptions(TypedDict):
    """The shell options ``main`` forwards to the interactive loop."""

    summarize_targets_fn: Callable[[ConfigDict], str]
    save_config_fn: Callable[[Path, ConfigDict], None]
    config_path: Path
    quit_app_error: type[BaseException]


def run_interactive_session(
    cfg: ConfigDict,
    *,
    summarize_targets_fn: Callable[..., str],
    save_config_fn: Callable[[Path, ConfigDict], None] | None = None,
    config_path: Path | None = None,
    quit_app_error: type[BaseException] | None = None,
    get_help_text_fn: Callable[[ConfigDict], str] | None = None,
    has_analyzed_targets_fn: Callable[[ConfigDict], bool] | None = None,
    refresh_ast_cache_fn: Callable[..., bool] | None = None,
    set_textual_menu_interaction_fn: Callable[[MenuInteraction | None], None] | None = None,
    clear_textual_menu_interaction_fn: Callable[[], None] | None = None,
    analysis_handlers: dict[str, Callable[..., object]] | None = None,
    get_enabled_analyzers_fn: Callable[[], list[AnalyzerSpec]] | None = None,
) -> None:
    # Phase-4 bridge: the Textual shell now binds direct handler functions and
    # interaction state, so the legacy ``app`` module is no longer involved.
    from ..application import analyze as analyze_application  # noqa: PLC0415
    from ..application import project as project_application  # noqa: PLC0415
    from ..config import config_path_location  # noqa: PLC0415
    from ..project import support as support_module  # noqa: PLC0415
    from ..ui._app_textual_app import run_textual_shell  # noqa: PLC0415

    run_textual_shell(
        cfg,
        summarize_targets_fn=summarize_targets_fn,
        save_config_fn=save_config if save_config_fn is None else save_config_fn,
        config_path=config_path_location() if config_path is None else config_path,
        quit_app_error=_quit_app_error() if quit_app_error is None else quit_app_error,
        get_help_text_fn=get_help_text if get_help_text_fn is None else get_help_text_fn,
        has_analyzed_targets_fn=(
            support_module.has_analyzed_targets if has_analyzed_targets_fn is None else has_analyzed_targets_fn
        ),
        refresh_ast_cache_fn=project_application.refresh_ast_cache
        if refresh_ast_cache_fn is None
        else refresh_ast_cache_fn,
        set_textual_menu_interaction_fn=(
            set_textual_menu_interaction if set_textual_menu_interaction_fn is None else set_textual_menu_interaction_fn
        ),
        clear_textual_menu_interaction_fn=(
            clear_textual_menu_interaction
            if clear_textual_menu_interaction_fn is None
            else clear_textual_menu_interaction_fn
        ),
        analysis_handlers=analysis_handler_fns() if analysis_handlers is None else analysis_handlers,
        get_enabled_analyzers_fn=(
            analyze_application.get_selectable_analyzers
            if get_enabled_analyzers_fn is None
            else get_enabled_analyzers_fn
        ),
    )


def summarize_targets(cfg: ConfigDict) -> str:
    from ..project import support as support_module  # noqa: PLC0415
    from . import menu as cli_menu  # noqa: PLC0415

    return cli_menu.summarize_targets(
        cfg,
        get_analyzed_targets_fn=support_module.get_analyzed_targets,
    )


def get_help_text(cfg: ConfigDict) -> str:
    from ..project import support as support_module  # noqa: PLC0415
    from . import menu as cli_menu  # noqa: PLC0415

    return cli_menu.get_help_text(
        cfg,
        get_analyzed_targets_fn=support_module.get_analyzed_targets,
        summarize_targets_fn=summarize_targets,
    )


def build_cli_parser() -> argparse.ArgumentParser:
    from .entry import build_cli_parser as _build_cli_parser  # noqa: PLC0415

    return _build_cli_parser()


def _stream_is_tty(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    if not callable(isatty):
        return False
    try:
        return bool(isatty())
    except (OSError, ValueError):
        return False


def interactive_terminal_available() -> bool:
    """Return whether the interactive shell's input and output are terminals.

    The Textual shell can only drive a real terminal. A pipe, a redirected
    file, or a closed stdin leaves it waiting forever or writing escape
    sequences into a non-terminal stream.
    """
    return _stream_is_tty(sys.stdin) and _stream_is_tty(sys.stdout)


def _interactive_unavailable_text() -> str:
    return (
        "sattlint: the interactive shell needs a terminal on stdin and stdout. "
        "Run a headless command instead, for example: "
        "sattlint analyze --project path/to/project.slproj"
    )


def _run_cli(argv: list[str]) -> int:
    from . import entry as cli_entry  # noqa: PLC0415

    return cli_entry.run_cli(argv)


def _quit_app_error() -> type[BaseException]:
    from ..core.interaction import QuitAppError  # noqa: PLC0415

    return QuitAppError


def main(
    argv: list[str] | None = None,
    *,
    run_cli_fn: Callable[[list[str]], int] = _run_cli,
    load_config_fn: Callable[[Path], tuple[ConfigDict, bool]] | None = None,
    config_path: Path | None = None,
    apply_debug_fn: Callable[[ConfigDict], None] | None = None,
    resolve_interactive_ui_mode_fn: Callable[[ConfigDict, str | None], str] | None = resolve_interactive_ui_mode,
    emit_output_fn: Callable[..., None] | None = None,
    pause_fn: Callable[[], None] | None = None,
    is_interactive_fn: Callable[[], bool] = interactive_terminal_available,
    build_parser_fn: Callable[[], argparse.ArgumentParser] = build_cli_parser,
    run_main_loop_fn: Callable[..., None] | None = None,
    summarize_targets_fn: Callable[[ConfigDict], str] | None = None,
    save_config_fn: Callable[[Path, ConfigDict], None] | None = None,
    quit_app_error: type[BaseException] | None = None,
) -> int:
    cli_args = [] if argv is None else argv
    if cli_args:
        return run_cli_fn(cli_args)

    if emit_output_fn is None:
        emit_output_fn = emit_output
    if pause_fn is None:
        pause_fn = pause
    if summarize_targets_fn is None:
        summarize_targets_fn = summarize_targets
    if save_config_fn is None:
        save_config_fn = save_config

    # The Textual shell needs a real terminal on both ends. Without this gate a
    # piped invocation hangs waiting for input or writes escape sequences into
    # a non-terminal stdout, so report the usage and the headless alternative.
    if not is_interactive_fn():
        emit_output_fn(build_parser_fn().format_help().rstrip())
        emit_output_fn(_interactive_unavailable_text())
        return 2

    if load_config_fn is None:
        load_config_fn = load_config
    if apply_debug_fn is None:
        apply_debug_fn = apply_debug
    if quit_app_error is None:
        quit_app_error = _quit_app_error()

    # The interactive shell owns diagnostics; headless commands keep stderr
    # reserved for their machine-readable channel. Without this the module
    # loggers stay unconfigured and debug output is never visible.
    configure_logging()

    if run_main_loop_fn is None:
        run_main_loop_fn = run_interactive_session
    if config_path is None:
        from .. import config as config_module  # noqa: PLC0415

        try:
            config_path = config_module.get_config_path()
        except OSError as exc:
            emit_output_fn(f"Failed to resolve the configuration directory: {exc}")
            return 2

    try:
        # The Textual shell always opens with no project loaded. Projects are
        # opened or created from within the shell via Open Project / New Project.
        try:
            cfg, default_used = load_config_fn(config_path)
        except (OSError, ValueError) as exc:
            emit_output_fn(f"Failed to load configuration from {config_path}: {exc}")
            return 1

        apply_debug_fn(cfg)
        if resolve_interactive_ui_mode_fn is not None:
            try:
                resolve_interactive_ui_mode_fn(cfg, None)
            except ValueError as exc:
                emit_output_fn(f"Interactive startup failed: {exc}")
                return 1
        if default_used:
            emit_output_fn("Warning: Default config created. Create or open a configuration before running analysis.")
            pause_fn()
        try:
            run_main_loop_kwargs: _MainLoopOptions = {
                "summarize_targets_fn": summarize_targets_fn,
                "save_config_fn": save_config_fn,
                "config_path": config_path,
                "quit_app_error": quit_app_error,
            }
            run_main_loop_fn(cfg, **run_main_loop_kwargs)
        finally:
            clear_textual_menu_interaction()
        return 0
    except quit_app_error:
        return 0


def cli(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    return main(list(argv))
