# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Wiring tests: TUI action, handler registration, and no CLI command."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from textual.css.query import NoMatches
from textual.widgets import Button, Static

from sattlint.application import change_review as change_review_application
from sattlint.change_review import ChangeReviewResult
from sattlint.cli import startup as app_module
from sattlint.cli.startup import analysis_handler_fns
from sattlint.config.types import ConfigDict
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

pytestmark = pytest.mark.unit

_CHANGE_REVIEW_CFG: dict[str, object] = {
    "analyzed_programs_and_libraries": ["TargetA"],
    "mode": "draft",
    "debug": False,
    "review": {"output_dir": ""},
}


def test_generate_change_review_handler_is_registered_for_tui() -> None:
    handlers = analysis_handler_fns()
    assert callable(handlers["generate_change_review"])


def test_generate_change_review_handler_requires_targets(tmp_path: Path) -> None:
    cfg = typed_cfg(
        {
            "analyzed_programs_and_libraries": [],
            "program_dir": str(tmp_path),
            "mode": "draft",
            "debug": False,
            "review": {"output_dir": ""},
        }
    )
    with pytest.raises(RuntimeError):
        change_review_application.generate_change_review(cfg, [])


def test_generate_change_review_continues_past_a_failed_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = typed_cfg(
        {
            "analyzed_programs_and_libraries": ["Bad", "Good"],
            "program_dir": str(tmp_path),
            "mode": "draft",
            "debug": False,
            "review": {"output_dir": ""},
        }
    )

    def fake_run_review(_cfg: ConfigDict, target: str, *, output_dir: Path) -> ChangeReviewResult:
        if target == "Bad":
            raise ValueError("target is stale")
        return cast(
            ChangeReviewResult,
            SimpleNamespace(html_path=output_dir / "Good - Change Review.html"),
        )

    monkeypatch.setattr(change_review_application, "run_review", fake_run_review)

    summary = change_review_application.generate_change_review(cfg, ["Bad", "Good"], output_dir=tmp_path)

    assert "generated for 1 target(s)" in summary
    assert "Good: Good - Change Review.html" in summary
    assert "failed for 1 target(s)" in summary
    assert "Bad: target is stale" in summary


def test_generate_change_review_reports_when_every_target_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = typed_cfg(
        {
            "analyzed_programs_and_libraries": ["Bad", "Worse"],
            "program_dir": str(tmp_path),
            "mode": "draft",
            "debug": False,
            "review": {"output_dir": ""},
        }
    )

    def fake_run_review(_cfg: ConfigDict, target: str, *, output_dir: Path) -> ChangeReviewResult:
        raise ValueError(f"{target} is stale")

    monkeypatch.setattr(change_review_application, "run_review", fake_run_review)

    with pytest.raises(RuntimeError) as exc_info:
        change_review_application.generate_change_review(cfg, ["Bad", "Worse"], output_dir=tmp_path)

    message = str(exc_info.value)
    assert "failed for every target" in message
    assert "Bad: Bad is stale" in message
    assert "Worse: Worse is stale" in message


def _allow_action(_kind: str) -> bool:
    return True


def _setup_has_targets() -> bool:
    return True


def test_change_review_action_invokes_handler_with_cfg_and_targets() -> None:
    captured: dict[str, object] = {}

    def fake_handler(cfg: ConfigDict, target_names: list[str], *, output_dir: Path | None = None) -> str:
        captured["cfg"] = cfg
        captured["targets"] = target_names
        captured["output_dir"] = output_dir
        return "generated"

    app_instance = make_textual_app(
        cfg=_CHANGE_REVIEW_CFG,
        project=False,
        analysis_handlers={"generate_change_review": fake_handler},
    )
    started: dict[str, object] = {}

    def start_action(
        label: str,
        fn: Callable[[], object],
        *,
        action_id: str,
        cancellable: bool = False,
    ) -> None:
        started.update(label=label, fn=fn, action_id=action_id)

    app_instance._start_action = start_action
    app_instance._setup_has_targets = _setup_has_targets
    app_instance._targets_action_allowed = _allow_action

    def _push_screen(_screen: object, callback: Callable[[object], None] | None = None) -> None:
        assert callback is not None
        callback(Path("/tmp/review-output"))

    app_instance.push_screen = _push_screen
    emitted: list[str] = []

    def emit_output(text: str) -> None:
        emitted.append(text)

    app_instance._emit_output_from_thread = emit_output

    app_instance._run_generate_change_review()

    assert started["label"] == "Generate Change Review"
    started_fn = started["fn"]
    assert callable(started_fn)
    started_fn()
    assert captured["targets"] == ["TargetA"]
    assert captured["output_dir"] == Path("/tmp/review-output")
    assert any("generated" in line for line in emitted)


def test_change_review_button_dispatch() -> None:
    app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
    calls: list[str] = []
    app_instance._run_generate_change_review = lambda: calls.append("pressed")

    app_instance.on_button_pressed(Button.Pressed(Button("", id="output-generate-change-review")))
    assert calls == ["pressed"]


def test_change_review_ui_controls_present() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            assert app_instance.query_one("#output-generate-change-review") is not None
            with pytest.raises(NoMatches):
                app_instance.query_one("#settings-edit-review-output-dir")
            description = str(app_instance.query_one("#output-description", Static).content)
            assert "one HTML report per target" in description

    asyncio.run(_run())


def test_review_cli_command_is_available() -> None:
    parser = app_module.build_cli_parser()
    args = parser.parse_args(["review", "--project", "demo.slproj"])
    assert args.command == "review"
    assert args.target == []
    assert args.output_dir is None
    assert args.format == "text"


def test_textual_change_review_uses_its_own_action_id(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()

    def _push_screen(_screen: object, callback: Callable[[object], None] | None = None) -> None:
        assert callback is not None
        callback(Path("/tmp/review-output"))

    app_instance.push_screen = _push_screen
    launched: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            launched.append((label, action_id))
        ),
    )

    app_instance._run_generate_change_review()

    assert launched == [("Generate Change Review", "action-change-review")]


def test_change_review_asks_for_output_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def fake_handler(cfg: ConfigDict, target_names: list[str], *, output_dir: Path | None = None) -> str:
        captured["output_dir"] = output_dir
        return "generated"

    async def _run() -> None:
        app_instance = make_textual_app(
            cfg=_CHANGE_REVIEW_CFG,
            project=False,
            analysis_handlers={"generate_change_review": fake_handler},
        )
        started: dict[str, object] = {}

        def _start_action(label: str, fn: Callable[[], object], **_kwargs: object) -> None:
            started.update(label=label, fn=fn)

        app_instance._start_action = _start_action
        app_instance._emit_output_from_thread = lambda _text: None

        app_instance._setup_has_targets = lambda: True
        app_instance._targets_action_allowed = lambda _action: True

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+5")
            await pilot.pause()
            app_instance._run_generate_change_review()
            await pilot.pause()

            picker = app_instance.screen
            assert type(picker).__name__ == "_FileBrowserScreenImpl"
            picker.dismiss(tmp_path)
            await pilot.pause()

        fn = started["fn"]
        assert callable(fn)
        fn()
        assert captured["output_dir"] == tmp_path

    asyncio.run(_run())


def test_change_review_cancel_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
    app_instance._setup_has_targets = lambda: True
    app_instance._targets_action_allowed = lambda _action: True
    messages: list[str] = []
    app_instance._write_output = messages.append
    started: list[str] = []
    app_instance._start_action = lambda label, *_args, **_kwargs: started.append(label)

    def _push_screen(_screen: object, callback: Callable[[object], None] | None = None) -> None:
        assert callback is not None
        callback(None)

    app_instance.push_screen = _push_screen

    app_instance._run_generate_change_review()

    assert started == []
    assert messages == ["Change Review canceled. No artifacts were written."]


def test_change_review_reuses_the_last_output_folder(tmp_path: Path) -> None:
    app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
    app_instance._setup_has_targets = lambda: True
    app_instance._targets_action_allowed = lambda _action: True
    app_instance._last_review_output_dir = tmp_path
    pushed: list[object] = []
    app_instance.push_screen = lambda screen, callback=None: pushed.append(screen)

    app_instance._run_generate_change_review()

    assert len(pushed) == 1
