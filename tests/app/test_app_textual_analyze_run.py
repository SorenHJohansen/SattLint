# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Running analyzers and streaming their output into the shell."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.widgets import Button

from sattlint import ui as app_textual
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase
from sattlint.project.io import init_project, load_project
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_setup as app_textual_setup_module
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_analyze_run_selected_executes_planned_steps_in_catalog_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    launched: list[tuple[str, str]] = []

    app_instance = make_textual_app(
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="alpha-analyzer",
                name="Alpha Analyzer",
                description="Alpha description",
                category="correctness",
            ),
            SimpleNamespace(
                key="beta-analyzer",
                name="Beta Analyzer",
                description="Beta description",
                category="correctness",
            ),
        ],
        analysis_handlers={
            "_run_checks": lambda _cfg, selected_keys: calls.append(
                ("checks", None if selected_keys is None else tuple(selected_keys))
            ),
        },
    )
    app_instance._analyze_selected_entry_ids = {"alpha-analyzer", "beta-analyzer"}
    app_instance._analyze_focused_entry_id = "alpha-analyzer"

    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            launched.append((label, action_id)),
            action_fn(None),
        ),
    )
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda _text: None)

    app_instance._run_selected_analyzers()

    assert launched == [("Run selected analyzers", "action-analyze")]
    assert calls == [("checks", ("alpha-analyzer", "beta-analyzer"))]
    assert app_instance._analyze_selected_entry_ids == {"alpha-analyzer", "beta-analyzer"}


def test_textual_analyze_run_uses_the_open_project_path_not_the_user_config(tmp_path: Path) -> None:
    recorded: list[str] = []

    def _handler(_cfg: object, _keys: object, *, project_path: str = "") -> object:
        recorded.append(project_path)
        return None

    app_instance = make_textual_app(project=False, analysis_handlers={"run_checks_result": _handler})
    app_instance._config_path = Path("/home/user/.config/sattlint/config.toml")
    app_instance._configured_target_names = lambda: ("TargetA",)
    app_instance._emit_output_from_thread = lambda _text: None

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert recorded == [""]

    project = init_project(tmp_path / "project" / ".slproj")
    app_instance._project = project
    app_instance._project_path = project.path

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert recorded[-1] == str(project.path)
    assert recorded[-1] != str(app_instance._config_path)


def test_textual_analyze_run_selected_surfaces_variable_issue_output_from_real_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_keys: list[list[str] | None] = []

    def _fake_checks(app_instance: app_textual.SattLintTextualApp, selected_keys: list[str] | None) -> None:
        app_instance._write_output("=== Target: ProgramA ===")
        app_instance._write_output("Variable issues: 12 findings")
        seen_keys.append(None if selected_keys is None else list(selected_keys))

    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="state-inference",
                    name="State inference",
                    description="Detect incorrect state inference.",
                    category="correctness",
                ),
            ],
            analysis_handlers={
                "_run_checks": lambda _local_cfg, selected_keys: _fake_checks(app_instance, selected_keys)
            },
        )
        monkeypatch.setattr(
            app_instance,
            "_start_action",
            lambda label, action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
                action_fn(None)
            ),
        )
        monkeypatch.setattr(
            app_instance,
            "_emit_output_from_thread",
            lambda text: app_instance._write_output(text),
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("state-inference")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(app_instance.query_one("#analyze-run-selected", Button)))
            await pilot.pause()
            await pilot.pause()

            output_text = str(getattr(app_instance.query_one("#output"), "text", ""))
            assert "=== Target: ProgramA ===" in output_text
            assert "Variable issues: 12 findings" in output_text
            assert "Report: Variable issues" not in output_text
            assert "Selected analyzers completed." in output_text
            assert app_instance.query_one("#interaction-host").has_class("active") is False
            assert app_instance._busy is False

    asyncio.run(_run())

    assert seen_keys == [["state-inference"]]


def test_textual_analyze_running_state_calls_out_output_location() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                ),
            ],
            analysis_handlers={"run_checks_result": lambda _cfg: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("comment-code")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._refresh_summary()
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_view()
            app_instance._refresh_shell_state()

            assert str(app_instance.query_one("#view-note").renderable) == (
                "Selected analyses are running. Live output is shown in the Run log below. "
                "Choose Cancel run (Esc) to stop it, or Quit to stop it and leave."
            )
            assert str(app_instance.query_one("#output-title").renderable) == (
                "Run log ⠋ - Run selected analyzers in progress"
            )

            app_instance._advance_output_title_spinner()
            assert str(app_instance.query_one("#output-title").renderable) == (
                "Run log ⠙ - Run selected analyzers in progress"
            )

            detail_text = str(app_instance.query_one("#analyze-detail").renderable)
            assert "Analyzer:" in detail_text
            assert "Description:" in detail_text

    asyncio.run(_run())


def test_textual_analyze_start_keeps_the_existing_run_log(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(analysis_handlers={"run_checks_result": lambda _cfg: None})

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._write_output("Earlier session line")
            await pilot.pause()

            monkeypatch.setattr(app_instance, "_start_action_thread", lambda _work, *, label, action_id: None)
            app_instance._start_action("Run selected analyses", lambda: None, action_id="action-analyze")
            await pilot.pause()

            output_text = getattr(app_instance.query_one("#output"), "text", "")
            assert "Earlier session line" in output_text
            assert "Starting Run selected analyses... Live output is shown in the Run log." in output_text

    asyncio.run(_run())


def test_textual_analyze_running_state_uses_calm_output_title_spinner(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    timer_calls = {"resume": 0, "pause": 0}
    timer = SimpleNamespace(
        resume=lambda: timer_calls.__setitem__("resume", timer_calls["resume"] + 1),
        pause=lambda: timer_calls.__setitem__("pause", timer_calls["pause"] + 1),
    )
    app_instance = make_textual_app(analysis_handlers={"run_checks_result": lambda _cfg: None})
    app_instance._busy = True
    app_instance._active_job_action_id = "action-analyze"
    app_instance._active_job_label = "Run selected analyses"

    monkeypatch.setattr(
        app_instance,
        "set_interval",
        lambda interval, callback, *, pause=False: (
            captured.update({"interval": interval, "callback": callback, "pause": pause}) or timer
        ),
    )

    app_instance._sync_output_title_spinner()

    assert captured["interval"] == app_textual_setup_module._OUTPUT_TITLE_SPINNER_INTERVAL_SECONDS
    assert captured["callback"] == app_instance._advance_output_title_spinner
    assert captured["pause"] is False
    assert timer_calls == {"resume": 0, "pause": 0}

    app_instance._sync_output_title_spinner()
    assert timer_calls == {"resume": 0, "pause": 0}

    app_instance._busy = False
    app_instance._sync_output_title_spinner()
    assert timer_calls == {"resume": 0, "pause": 1}

    app_instance._busy = True
    app_instance._sync_output_title_spinner()
    assert timer_calls == {"resume": 1, "pause": 1}


def test_textual_analyze_output_title_spinner_advances_one_frame_per_tick() -> None:
    frames = app_textual_setup_module._OUTPUT_TITLE_SPINNER_FRAMES

    async def _run() -> None:
        app_instance = make_textual_app(analysis_handlers={"run_checks_result": lambda _cfg: None})
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Run selected analyses"
            app_instance.set_interval = lambda *_args, **_kwargs: SimpleNamespace(
                resume=lambda: None, pause=lambda: None
            )
            app_instance._refresh_shell_state()

            assert str(app_instance.query_one("#output-title").renderable).startswith(f"Run log {frames[0]}")
            for expected in (*frames[1:], frames[0]):
                app_instance._advance_output_title_spinner()
                assert str(app_instance.query_one("#output-title").renderable).startswith(f"Run log {expected}")

            app_instance._advance_output_title_spinner()
            assert str(app_instance.query_one("#output-title").renderable).startswith(f"Run log {frames[1]}")

            app_instance._refresh_shell_state()
            assert str(app_instance.query_one("#output-title").renderable).startswith(f"Run log {frames[1]}")

            app_instance._busy = False
            app_instance._refresh_shell_state()
            app_instance._busy = True
            app_instance._refresh_shell_state()
            assert str(app_instance.query_one("#output-title").renderable).startswith(f"Run log {frames[0]}")

    asyncio.run(_run())


def test_textual_analyze_buttons_unlock_after_finish_action() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["DemoTarget.s"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                ),
            ],
            analysis_handlers={"run_checks_result": lambda _cfg: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("comment-code")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", True) is False
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", True) is False

            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._refresh_summary()
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", False) is True
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", False) is True

            app_instance._finish_action()
            await pilot.pause()

            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", True) is False
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", True) is False
            assert str(app_instance.query_one("#output-title").renderable) == "Run log"
            assert "Selected analyses are running." not in str(app_instance.query_one("#view-note").renderable)

    asyncio.run(_run())


def test_textual_analyze_view_exposes_cancel_for_a_cancellable_run() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["DemoTarget.s"]})

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            cancel_button = app_instance.query_one("#analyze-cancel-run")
            assert cancel_button.disabled is True

            app_instance._busy = True
            app_instance._active_job_action_id = "action-analyze"
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._active_cancellation = SimpleNamespace(cancel=lambda **_kwargs: None)
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert cancel_button.disabled is False

            app_instance._cancel_requested = True
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert cancel_button.disabled is True

            app_instance._finish_action()
            await pilot.pause()

            assert cancel_button.disabled is True

    asyncio.run(_run())


def test_textual_cancel_run_requests_analysis_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    calls: list[dict[str, object]] = []
    messages: list[str] = []
    app_instance._busy = True
    app_instance._active_job_action_id = "action-analyze"
    app_instance._active_cancellation = SimpleNamespace(cancel=lambda **kwargs: calls.append(kwargs))

    monkeypatch.setattr(app_instance, "_write_output", messages.append)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)

    app_instance.action_cancel_run()
    # A second press is a no-op; the child is already being stopped.
    app_instance.action_cancel_run()

    assert calls == [{}]
    assert app_instance._cancel_requested is True
    assert messages == ["Cancelling the run. Analyzer workers are being stopped."]


def test_textual_analyze_run_selected_reports_missing_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    started: list[tuple[str, str]] = []

    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                description="Detect incorrect state inference.",
                category="correctness",
            ),
        ],
        analysis_handlers={},
    )
    app_instance._analyze_selected_entry_ids = {"state-inference"}

    def record_output(text: str) -> None:
        lines.extend(text.splitlines())

    monkeypatch.setattr(app_instance, "_write_output", record_output)
    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            started.append((label, action_id)),
            action_fn(None),
        ),
    )
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", record_output)

    app_instance._run_selected_analyzers()

    assert started == [("Run selected analyzers", "action-analyze")]
    assert any("The analyzer runner is unavailable" in line for line in lines)


def test_textual_analyze_note_text_no_stale_planner_references() -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="comment-code",
                name="Commented-out code",
                description="Detect commented-out code.",
                category="code-quality",
            ),
        ],
    )
    app_instance._analyze_selected_entry_ids = {"comment-code"}
    app_instance._analyze_focused_entry_id = "comment-code"

    note = app_instance._analyze_note_text()

    assert "1 analyzer selected. Use Run selected analyzers." in note

    app_instance._analyze_selected_entry_ids.clear()
    assert "Select one or more analyzers below to run." in app_instance._analyze_note_text()


def test_textual_analyze_note_text_running_state_avoids_stale_plan() -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="comment-code",
                name="Commented-out code",
                description="Detect commented-out code.",
                category="code-quality",
            ),
        ],
    )
    app_instance._analyze_selected_entry_ids = {"comment-code"}
    app_instance._busy = True
    app_instance._active_job_action_id = "action-analyze"

    note = app_instance._analyze_note_text()
    assert "Selected analyses are running." in note


def test_textual_execute_analyzers_dispatches_to_run_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    called: list[list[str] | None] = []

    app_instance = make_textual_app(
        analysis_handlers={
            "_run_checks": lambda _cfg, selected_keys: called.append(
                None if selected_keys is None else list(selected_keys)
            )
        }
    )
    selected_keys = ("alpha-analyzer", "beta-analyzer")

    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda text: emitted.append(text))

    app_instance._execute_analyzers(selected_keys)

    assert emitted == [
        "Selected analyzers completed.",
    ]
    assert called == [["alpha-analyzer", "beta-analyzer"]]


def test_textual_execute_analyzers_forwards_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[object] = []
    emitted: list[str] = []
    finished: list[str] = []

    def _handler(_cfg: object, _keys: object, *, cancellation: object = None) -> SimpleNamespace:
        received.append(cancellation)
        return SimpleNamespace(failures=(), analyzer_failures=(), cancelled=True, run_id=None)

    app_instance = make_textual_app(analysis_handlers={"run_checks_result": _handler})
    token = object()

    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)
    monkeypatch.setattr(app_instance, "_call_on_ui", lambda callback, *args, **kwargs: callback(*args, **kwargs))
    monkeypatch.setattr(app_instance, "_finish_analysis_run", lambda _result: finished.append("finished"))

    app_instance._execute_analyzers(("alpha-analyzer",), cancellation=token)

    assert received == [token]
    assert emitted[-1] == "Analysis cancelled."
    assert finished == []


def test_textual_execute_analyzers_requests_the_concise_run_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[str] = []

    def _handler(_cfg: object, _keys: object, *, report_detail: str = "") -> SimpleNamespace:
        received.append(report_detail)
        return SimpleNamespace(failures=(), analyzer_failures=(), cancelled=True, run_id=None)

    app_instance = make_textual_app(analysis_handlers={"run_checks_result": _handler})
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda _text: None)
    monkeypatch.setattr(app_instance, "_call_on_ui", lambda _callback, *_args, **_kwargs: None)

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert received == ["summary"]


def test_textual_execute_analyzers_streams_runner_output(monkeypatch: pytest.MonkeyPatch) -> None:
    streamed: list[str] = []

    def _handler(_cfg: object, _keys: object, *, emit_output: object = None) -> SimpleNamespace:
        assert callable(emit_output)
        emit_output("target header from the runner")
        return SimpleNamespace(failures=(), analyzer_failures=(), cancelled=False, run_id=None)

    app_instance = make_textual_app(analysis_handlers={"run_checks_result": _handler})
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda text: streamed.append(text))
    monkeypatch.setattr(app_instance, "_finish_analysis_run", lambda _result: None)
    monkeypatch.setattr(app_instance, "call_from_thread", lambda fn, *args: fn(*args))

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert "target header from the runner" in streamed
    assert streamed[-1] == "Selected analyzers completed."


def test_textual_execute_analyzers_forwards_progress_events(monkeypatch: pytest.MonkeyPatch) -> None:
    applied: list[AnalysisProgressEvent] = []

    def _handler(_cfg: object, _keys: object, *, progress: object = None) -> SimpleNamespace:
        assert callable(progress)
        progress(
            AnalysisProgressEvent(
                phase=ProgressPhase.LOADING,
                target_total=1,
                target_index=1,
                target_name="TargetA",
            )
        )
        return SimpleNamespace(failures=(), analyzer_failures=(), cancelled=False, run_id=None)

    app_instance = make_textual_app(analysis_handlers={"run_checks_result": _handler})
    monkeypatch.setattr(app_instance, "_apply_analysis_progress", applied.append)
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda _text: None)
    monkeypatch.setattr(
        app_instance,
        "_call_on_ui",
        lambda callback, *args, **kwargs: callback(*args, **kwargs),
    )
    monkeypatch.setattr(app_instance, "_finish_analysis_run", lambda _result: None)

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert [event.phase for event in applied] == [ProgressPhase.LOADING]
    assert applied[0].target_name == "TargetA"


def test_textual_finish_analysis_run_reports_a_run_without_stored_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    messages: list[str] = []
    activated: list[str] = []

    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "_activate_view", lambda view_name: activated.append(view_name))

    app_instance._finish_analysis_run(SimpleNamespace(run_id=None))

    assert activated == []
    assert messages == ["This run was not saved to run history, so the Results view still shows earlier runs."]

    app_instance._finish_analysis_run(SimpleNamespace(run_id="stored-run"))

    assert activated == ["results"]
    assert messages[-1] == "View findings in Results."


def test_textual_finish_analysis_run_without_history_invalidates_the_run_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    invalidated: list[bool] = []
    monkeypatch.setattr(app_instance, "_invalidate_results_run_cache", lambda: invalidated.append(True))
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._finish_analysis_run(SimpleNamespace(run_id=None))

    # A history-disabled run still applies the retention cut, so the cached
    # listing must be dropped even though no run id was returned.
    assert invalidated == [True]


def test_textual_execute_analyzers_reports_target_load_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    result = SimpleNamespace(failures=(SimpleNamespace(target_name="Broken"),))
    app_instance = make_textual_app(
        analysis_handlers={"run_checks_result": lambda _cfg, _keys: result},
    )

    monkeypatch.setattr(app_instance, "_emit_output_from_thread", lambda text: emitted.append(text))
    monkeypatch.setattr(app_instance, "call_from_thread", lambda *_args: None)

    app_instance._execute_analyzers(("alpha-analyzer",))

    assert emitted == [
        "Analysis finished with problems: 1 target(s) could not be loaded (Broken). Review the output above.",
    ]


def test_textual_analyze_running_note_offers_cancellation() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["DemoTarget.s"]})

    app_instance._busy = True
    app_instance._active_job_action_id = "action-analyze"

    note = app_instance._analyze_note_text()

    assert "Selected analyses are running." in note
    assert "Cancel run (Esc)" in note

    app_instance._cancel_requested = True

    assert "Cancelling the run." in app_instance._analyze_note_text()


def test_textual_execute_analyzers_reports_missing_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    emitted: list[str] = []
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": []},
        analysis_handlers={"run_checks_result": lambda *_args: calls.append(_args)},
    )
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)

    app_instance._execute_analyzers(("timing",))

    assert calls == []
    assert emitted == [
        "No configured analysis targets are available.",
    ]


@pytest.mark.parametrize(
    ("result_fields", "expected_problem"),
    [
        (
            {"failures": (SimpleNamespace(target_name="Broken"),)},
            "1 target(s) could not be loaded (Broken)",
        ),
        (
            {"analyzer_failures": (SimpleNamespace(analyzer_name="Alpha"),)},
            "1 analyzer(s) failed (Alpha)",
        ),
        (
            {
                "failures": (SimpleNamespace(target_name="Broken"),),
                "total_failed_targets": 3,
                "analyzer_failures": (
                    SimpleNamespace(analyzer_name="Alpha"),
                    SimpleNamespace(analyzer_name="Beta"),
                ),
            },
            "3 target(s) could not be loaded (Broken); 2 analyzer(s) failed (Alpha, Beta)",
        ),
    ],
    ids=["target-failures", "analyzer-failures", "both"],
)
def test_textual_execute_analyzers_reports_every_run_problem(
    monkeypatch: pytest.MonkeyPatch,
    result_fields: dict[str, object],
    expected_problem: str,
) -> None:
    emitted: list[str] = []
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        analysis_handlers={
            "run_checks_result": lambda _cfg, _keys, fields=result_fields: SimpleNamespace(
                cancelled=False, run_id=None, **fields
            )
        },
    )
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)
    monkeypatch.setattr(app_instance, "_call_on_ui", lambda *_args, **_kwargs: None)

    app_instance._execute_analyzers(("timing",))

    assert emitted[-1] == f"Analysis finished with problems: {expected_problem}. Review the output above."


def test_textual_clear_selected_analyzers_without_a_selection_keeps_the_output() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._write_output("extra output")
            await pilot.pause()
            app_instance._analyze_selected_entry_ids.clear()

            app_instance._clear_selected_analyzers()
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()
            assert "extra output" in getattr(app_instance.query_one("#output"), "text", "")

    asyncio.run(_run())


def test_textual_generate_change_review_stops_without_configured_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})
    messages: list[str] = []
    starts: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", messages.append)
    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, _action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            starts.append(label)
        ),
    )

    app_instance._run_generate_change_review()

    assert starts == []
    assert messages == []
    assert app_instance._status_message == "No configured analysis targets are available for analysis."
    assert app_instance._status_message_level == "warning"


def test_textual_generate_change_review_stops_when_setup_has_no_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})
    messages: list[str] = []
    starts: list[str] = []
    monkeypatch.setattr(app_instance, "_targets_action_allowed", lambda _action: True)
    monkeypatch.setattr(app_instance, "_write_output", messages.append)
    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, _action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            starts.append(label)
        ),
    )

    app_instance._run_generate_change_review()

    assert starts == []
    assert messages == []
    assert app_instance._status_message == "No configured analysis targets are available for Change Review."
    assert app_instance._status_message_level == "warning"


def test_textual_execute_generate_change_review_uses_the_open_project_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def handler(cfg: object, targets: object, *, output_dir: object = None) -> str:
        captured["cfg"] = cfg
        captured["targets"] = targets
        return "Review written to /tmp/review.md"

    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        analysis_handlers={"generate_change_review": handler},
    )
    emitted: list[str] = []
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)

    app_instance._execute_generate_change_review()

    assert captured["cfg"] is app_instance._cfg
    assert captured["targets"] == ["TargetA", "TargetB"]
    assert emitted == [
        "Generating Change Review for the open configuration...",
        "Review written to /tmp/review.md",
    ]


def test_textual_execute_generate_change_review_accepts_explicit_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def handler(cfg: object, targets: object, *, output_dir: object = None) -> str:
        captured["cfg"] = cfg
        captured["targets"] = targets
        return "Review written to /tmp/explicit.md"

    app_instance = make_textual_app(
        analysis_handlers={"generate_change_review": handler},
    )
    emitted: list[str] = []
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)
    explicit_cfg: dict[str, object] = {"analyzed_programs_and_libraries": ["ExplicitTarget"]}

    app_instance._execute_generate_change_review(explicit_cfg, ["ExplicitTarget"])

    assert captured["cfg"] is explicit_cfg
    assert captured["targets"] == ["ExplicitTarget"]
    assert emitted[-1] == "Review written to /tmp/explicit.md"


def test_textual_execute_generate_change_review_reports_an_unavailable_generator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        analysis_handlers={},
    )
    emitted: list[str] = []
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)

    app_instance._execute_generate_change_review()

    assert emitted == [
        "Generating Change Review for the open configuration...",
        "The Change Review generator is unavailable in the current Textual session.",
    ]


def test_textual_execute_generate_change_review_reports_a_generation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_cfg: object, _targets: object, *, output_dir: object = None) -> str:
        raise ValueError("output directory is unavailable")

    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA"]},
        analysis_handlers={"generate_change_review": handler},
    )
    emitted: list[str] = []
    monkeypatch.setattr(app_instance, "_emit_output_from_thread", emitted.append)

    app_instance._execute_generate_change_review()

    assert emitted == [
        "Generating Change Review for the open configuration...",
        "Change Review failed: output directory is unavailable",
    ]


def _analyzer_specs() -> list[object]:
    return [SimpleNamespace(key="alpha", name="Alpha", description="Alpha checks", category="correctness")]


def test_persist_analyzer_selection_writes_the_project(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    assert app_instance._project is not None
    app_instance._analyze_selected_entry_ids = {"alpha"}
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", messages.append)

    app_instance._persist_analyzer_selection()

    assert load_project(app_instance._project.path).data["analyzers"] == ["alpha"]
    assert messages == []
    assert app_instance._dirty is False


def test_persist_analyzer_selection_preserves_the_previous_dirty_state() -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    app_instance._analyze_selected_entry_ids = {"alpha"}
    app_instance._dirty = True

    app_instance._persist_analyzer_selection()

    assert load_project(app_instance._project.path).data["analyzers"] == ["alpha"]
    assert app_instance._dirty is True


def test_persist_analyzer_selection_keeps_the_selection_and_reports_once_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    app_instance._analyze_selected_entry_ids = {"alpha"}
    app_instance._project.data["analyzers"] = []
    messages: list[str] = []
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(app_instance, "_write_output", messages.append)
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(app_textual_actions_module, "_save_slproj", _fail)

    app_instance._persist_analyzer_selection()
    app_instance._persist_analyzer_selection()

    assert app_instance._analyze_selected_entry_ids == {"alpha"}
    assert app_instance._dirty is True
    assert errors == []
    assert messages == []
    assert "Could not save the analyzer selection" in app_instance._status_message
    assert app_instance._status_message_level == "warning"
    # The selection stays in memory, but the file on disk is unchanged.
    assert load_project(app_instance._project.path).data["analyzers"] == []


def test_persist_analyzer_selection_clears_its_own_dirty_flag_on_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    app_instance._analyze_selected_entry_ids = {"alpha"}
    monkeypatch.setattr(app_instance, "_persist_project", lambda **_kwargs: False)

    app_instance._persist_analyzer_selection()

    assert app_instance._dirty is True
    assert app_instance._analyzer_save_failed is True

    monkeypatch.setattr(app_instance, "_persist_project", lambda **_kwargs: True)
    app_instance._persist_analyzer_selection()

    assert app_instance._dirty is False
    assert app_instance._analyzer_save_failed is False


def test_clear_selected_analyzers_keeps_a_failed_save_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    app_instance._analyze_selected_entry_ids = {"alpha"}
    monkeypatch.setattr(app_instance, "_persist_project", lambda **_kwargs: False)
    monkeypatch.setattr(app_instance, "_show_analyzer_detail_placeholder", lambda: None)

    app_instance._clear_selected_analyzers()

    assert app_instance._status_message_level == "warning"
    assert "Could not save the analyzer selection" in app_instance._status_message
    assert app_instance._analyze_selected_entry_ids == set()


def test_select_all_analyzers_keeps_a_failed_save_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    monkeypatch.setattr(app_instance, "_persist_project", lambda **_kwargs: False)

    app_instance._select_all_analyzers()

    assert app_instance._status_message_level == "warning"
    assert "Could not save the analyzer selection" in app_instance._status_message
    assert app_instance._analyze_selected_entry_ids == {"alpha"}


def test_persist_analyzer_selection_skips_a_missing_project_and_a_migration() -> None:
    no_project = make_textual_app(project=False)
    no_project._persist_analyzer_selection()

    app_instance = make_textual_app(get_enabled_analyzers_fn=_analyzer_specs)
    app_instance._analyze_selected_entry_ids = {"alpha"}
    app_instance._migration_required = True

    app_instance._persist_analyzer_selection()

    assert app_instance._dirty is True
    assert "Migrate" in app_instance._status_message
    assert load_project(app_instance._project.path).data["analyzers"] == []

    app_instance._migration_required = False
    object.__setattr__(app_instance, "_project", SimpleNamespace(data=None))
    app_instance._persist_analyzer_selection()

    assert app_instance._dirty is True
    assert app_instance._status_message_level == "warning"


def test_analysis_refuses_a_dirty_project() -> None:
    app_instance = make_textual_app()
    app_instance._dirty = True
    started: list[object] = []
    app_instance._start_action = lambda *args, **kwargs: started.append((args, kwargs))

    app_instance._run_selected_analyzers()

    assert started == []
    assert app_instance._status_message == "Save the configuration before running analysis."


def test_change_review_refuses_a_dirty_project() -> None:
    app_instance = make_textual_app()
    app_instance._dirty = True
    pushed: list[object] = []
    app_instance.push_screen = lambda *args, **kwargs: pushed.append((args, kwargs))

    app_instance._run_generate_change_review()

    assert pushed == []
    assert app_instance._status_message == "Save the configuration before generating a Change Review."
