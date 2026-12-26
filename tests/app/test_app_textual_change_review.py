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
from sattlint.application.change_review import (
    ChangeReviewFailure,
    ChangeReviewOutcome,
    ChangeReviewSourceError,
    GeneratedChangeReview,
    format_change_review_summary,
)
from sattlint.change_review import ChangeReviewResult
from sattlint.cli import startup as app_module
from sattlint.cli.startup import analysis_handler_fns
from sattlint.config.types import ConfigDict
from sattlint.project.io import init_project
from sattlint.ui import _app_textual_analyze as analyze_module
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
    assert handlers["generate_change_review"] is change_review_application.generate_change_review


def test_run_change_review_handler_is_registered_for_tui() -> None:
    handlers = analysis_handler_fns()
    assert handlers["run_change_review"] is change_review_application.run_change_review


def test_format_change_review_summary_lists_generated_and_failed_targets(tmp_path: Path) -> None:
    outcome = ChangeReviewOutcome(
        output_dir=tmp_path,
        generated=(
            GeneratedChangeReview(target="Good", html_path=tmp_path / "Good - Change Review.html"),
            GeneratedChangeReview(target="Also Good", html_path=tmp_path / "Also Good - Change Review.html"),
        ),
        failures=(ChangeReviewFailure(target="Bad", message="target is stale"),),
    )

    summary = format_change_review_summary(outcome)

    assert summary.splitlines() == [
        f"Change Review generated for 2 target(s) in {tmp_path}:",
        "- Good: Good - Change Review.html",
        "- Also Good: Also Good - Change Review.html",
        "Change Review failed for 1 target(s):",
        "- Bad: target is stale",
    ]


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
    monkeypatch.setattr(change_review_application, "review_target_source_problem", lambda _cfg, _target: None)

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
    monkeypatch.setattr(change_review_application, "review_target_source_problem", lambda _cfg, _target: None)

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


def test_change_review_action_reports_source_preflight_failures_from_the_worker() -> None:
    source_error = ChangeReviewSourceError(
        (
            ChangeReviewFailure(
                target="Ghost",
                message="Change Review requires a draft .s source for target 'Ghost'; resolved Ghost.x.",
            ),
        )
    )

    def failing_handler(_cfg: ConfigDict, _targets: list[str], *, output_dir: Path | None = None) -> object:
        del output_dir
        raise source_error

    app_instance = make_textual_app(
        cfg=_CHANGE_REVIEW_CFG,
        project=False,
        analysis_handlers={"run_change_review": failing_handler},
    )
    emitted: list[str] = []
    statuses: list[tuple[str, str]] = []
    app_instance._emit_output_from_thread = emitted.append
    app_instance._call_on_ui = lambda callback, *args, **kwargs: callback(*args, **kwargs)
    app_instance.set_status = lambda message, level="info": statuses.append((str(message), str(level)))

    app_instance._execute_generate_change_review()

    assert len(emitted) == 2
    assert emitted[0] == "Generating Change Review for the open configuration..."
    assert "Ghost" in emitted[-1]
    assert "draft .s source" in emitted[-1]
    assert statuses and "Ghost" in statuses[0][0]
    assert statuses[0][1] == "error"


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
    assert messages == []
    assert app_instance._status_message == "Change Review canceled. No artifacts were written."
    assert app_instance._status_message_level == "info"


def test_change_review_reuses_the_last_output_folder(tmp_path: Path) -> None:
    app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
    app_instance._setup_has_targets = lambda: True
    app_instance._targets_action_allowed = lambda _action: True
    app_instance._last_review_output_dir = tmp_path
    pushed: list[object] = []
    app_instance.push_screen = lambda screen, callback=None: pushed.append(screen)

    app_instance._run_generate_change_review()

    assert len(pushed) == 1


def test_change_review_picker_starts_at_the_configured_default(tmp_path: Path) -> None:
    configured = tmp_path / "configured-review"
    app_instance = make_textual_app(
        cfg={
            "analyzed_programs_and_libraries": ["TargetA"],
            "mode": "draft",
            "debug": False,
            "review": {"output_dir": str(configured)},
        },
        project=False,
    )
    app_instance._setup_has_targets = lambda: True
    app_instance._targets_action_allowed = lambda _action: True
    pushed: list[object] = []
    app_instance.push_screen = lambda screen, callback=None: pushed.append(screen)

    app_instance._run_generate_change_review()

    assert len(pushed) == 1
    screen = pushed[0]
    assert getattr(screen, "_start_paths", None) == [configured]


def test_structured_change_review_outcome_is_stored_and_formatted() -> None:
    outcome = ChangeReviewOutcome(
        output_dir=Path("/tmp/review"),
        generated=(GeneratedChangeReview(target="TargetA", html_path=Path("/tmp/review/TargetA.html")),),
        failures=(),
    )
    calls: list[str] = []

    def fake_handler(_cfg: ConfigDict, _targets: list[str], *, output_dir: Path | None = None) -> object:
        calls.append("run")
        return outcome

    app_instance = make_textual_app(
        cfg=_CHANGE_REVIEW_CFG, project=False, analysis_handlers={"run_change_review": fake_handler}
    )
    emitted: list[str] = []
    applied: list[object] = []
    app_instance._emit_output_from_thread = emitted.append
    app_instance._call_on_ui = lambda callback, *args, **kwargs: callback(*args, **kwargs)
    app_instance._apply_change_review_outcome = lambda value: applied.append(value)

    app_instance._execute_generate_change_review()

    assert calls == ["run"]
    assert applied == [outcome]
    assert emitted[-1] == format_change_review_summary(outcome)


def test_structured_change_review_handler_is_preferred_over_the_string_wrapper() -> None:
    outcome = ChangeReviewOutcome(output_dir=Path("/tmp/review"), generated=(), failures=())
    calls: list[str] = []

    def structured(_cfg: ConfigDict, _targets: list[str], *, output_dir: Path | None = None) -> object:
        calls.append("structured")
        return outcome

    def wrapper(_cfg: ConfigDict, _targets: list[str], *, output_dir: Path | None = None) -> str:
        calls.append("wrapper")
        return "wrapper summary"

    app_instance = make_textual_app(
        cfg=_CHANGE_REVIEW_CFG,
        project=False,
        analysis_handlers={"run_change_review": structured, "generate_change_review": wrapper},
    )
    app_instance._emit_output_from_thread = lambda _text: None
    app_instance._call_on_ui = lambda callback, *args, **kwargs: callback(*args, **kwargs)
    app_instance._apply_change_review_outcome = lambda _value: None

    app_instance._execute_generate_change_review()

    assert calls == ["structured"]


def test_change_review_label_ignores_a_missing_widget(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
    queried: list[str] = []

    def _missing(_host: object, selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise NoMatches("missing widget")

    monkeypatch.setattr(analyze_module, "_query_required", _missing)

    app_instance._refresh_change_review_label()

    # The label lookup is attempted once and the missing widget ends the refresh.
    assert queried == ["#output-last-review"]


def test_change_review_label_falls_back_when_an_artifact_path_cannot_resolve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "reviews"
    html_path = output_dir / "TargetA.html"
    outcome = ChangeReviewOutcome(
        output_dir=output_dir,
        generated=(GeneratedChangeReview(target="TargetA", html_path=html_path),),
        failures=(),
    )
    original_resolve = Path.resolve

    def _resolve(self: Path, strict: bool = False) -> Path:
        if self == html_path:
            raise OSError("cannot resolve")
        return original_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", _resolve)

    async def _run() -> None:
        app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
        app_instance._last_review_outcome = outcome

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+5")
            await pilot.pause()

            label = str(app_instance.query_one("#output-last-review").renderable)
            assert f"Last output folder: {output_dir}" in label
            assert f"TargetA: {html_path}" in label

    asyncio.run(_run())


def test_structured_change_review_handler_can_return_a_plain_summary() -> None:
    def fake_handler(_cfg: ConfigDict, _targets: list[str], *, output_dir: Path | None = None) -> object:
        del output_dir
        return "plain summary"

    app_instance = make_textual_app(
        cfg=_CHANGE_REVIEW_CFG,
        project=False,
        analysis_handlers={"run_change_review": fake_handler},
    )
    emitted: list[str] = []
    app_instance._emit_output_from_thread = emitted.append
    app_instance._call_on_ui = lambda _callback, *_args, **_kwargs: None

    app_instance._execute_generate_change_review()

    assert emitted[-1] == "plain summary"


def test_change_review_view_shows_last_outcome_and_survives_view_switches(tmp_path: Path) -> None:
    output_dir = tmp_path / "reviews"
    target_a = output_dir / "TargetA.html"
    target_b = output_dir / "TargetB.html"
    outcome = ChangeReviewOutcome(
        output_dir=output_dir,
        generated=(
            GeneratedChangeReview(target="TargetA", html_path=target_a),
            GeneratedChangeReview(target="TargetB", html_path=target_b),
        ),
        failures=(),
    )

    async def _run() -> None:
        app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+5")
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert "No Change Review generated in this session" in label
            assert "Default output folder:" in label

            app_instance._apply_change_review_outcome(outcome)
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert f"Last output folder: {output_dir}" in label
            assert f"TargetA: {target_a.resolve()}" in label
            assert f"TargetB: {target_b.resolve()}" in label

            await pilot.press("ctrl+1")
            await pilot.pause()
            await pilot.press("ctrl+5")
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert f"Last output folder: {output_dir}" in label

    asyncio.run(_run())


def test_change_review_view_shows_partial_and_total_failures(tmp_path: Path) -> None:
    output_dir = tmp_path / "reviews"
    good_html = output_dir / "Good.html"
    partial = ChangeReviewOutcome(
        output_dir=output_dir,
        generated=(GeneratedChangeReview(target="Good", html_path=good_html),),
        failures=(ChangeReviewFailure(target="Bad", message="target is stale"),),
    )
    total = ChangeReviewOutcome(
        output_dir=output_dir,
        generated=(),
        failures=(ChangeReviewFailure(target="Bad", message="target is stale"),),
    )

    async def _run() -> None:
        app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
        app_instance._setup_has_targets = lambda: True

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+5")
            await pilot.pause()

            app_instance._apply_change_review_outcome(partial)
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert f"Last output folder: {output_dir}" in label
            assert f"Good: {good_html.resolve()}" in label
            assert "Bad: target is stale" in label
            assert app_instance._status_message_level == "warning"

            app_instance._apply_change_review_outcome(total)
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert "Bad: target is stale" in label
            assert app_instance._status_message_level == "error"

    asyncio.run(_run())


def test_loading_another_project_clears_the_last_review_outcome(tmp_path: Path) -> None:
    outcome = ChangeReviewOutcome(
        output_dir=Path("/home/user/reviews"),
        generated=(GeneratedChangeReview(target="TargetA", html_path=Path("/home/user/reviews/TargetA.html")),),
        failures=(),
    )

    async def _run() -> None:
        app_instance = make_textual_app(cfg=_CHANGE_REVIEW_CFG, project=False)
        app_instance._last_review_outcome = outcome

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+5")
            await pilot.pause()
            assert "Last output folder" in str(app_instance.query_one("#output-last-review").renderable)

            project = init_project(tmp_path / "other" / ".slproj")
            app_instance._apply_loaded_project(project)
            await pilot.pause()

            assert app_instance._last_review_outcome is None
            await pilot.press("ctrl+5")
            await pilot.pause()
            label = str(app_instance.query_one("#output-last-review").renderable)
            assert "No Change Review generated in this session" in label

    asyncio.run(_run())
