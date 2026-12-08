# pyright: reportPrivateUsage=false
"""Live analysis progress in the shell's status bar."""

from __future__ import annotations

import asyncio
import time

import pytest
from textual.css.query import NoMatches

from sattlint.application.progress_text import analysis_start_message
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase
from sattlint.ui import _app_textual_progress as progress_module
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


def _state(**kwargs: object) -> progress_module._AnalysisProgressState:
    return progress_module._AnalysisProgressState(**kwargs)  # type: ignore[arg-type]


def test_percent_counts_completed_analyzers_and_targets() -> None:
    def state(**kwargs: object) -> progress_module._AnalysisProgressState:
        return _state(**{"target_total": 2, "analyzer_total": 2, **kwargs})

    assert progress_module._analysis_progress_percent(state(phase=ProgressPhase.START)) == 0
    assert (
        progress_module._analysis_progress_percent(
            state(phase=ProgressPhase.ANALYZING, target_index=1, analyzer_index=2)
        )
        == 25
    )
    assert (
        progress_module._analysis_progress_percent(
            state(
                phase=ProgressPhase.TARGET_COMPLETE,
                target_index=1,
                completed_target_seconds=(4.0,),
            )
        )
        == 50
    )
    assert (
        progress_module._analysis_progress_percent(
            state(
                phase=ProgressPhase.ANALYZING,
                target_index=2,
                analyzer_index=2,
                completed_target_seconds=(4.0,),
            )
        )
        == 75
    )


def test_percent_includes_project_wide_analyzers() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=2,
        analyzer_total=2,
        project_wide_total=1,
        completed_target_seconds=(4.0, 5.0),
        analyzer_index=1,
        project_wide=True,
    )

    assert progress_module._analysis_progress_percent(state) == 80


def test_eta_averages_the_targets_that_already_finished() -> None:
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=3,
        analyzer_total=2,
        target_started_at=100.0,
        target_index=2,
        completed_target_seconds=(10.0,),
    )

    assert progress_module._analysis_eta_seconds(state, now=102.0, run_started_at=50.0) == 18.0


def test_eta_estimates_the_first_target_from_analyzer_progress() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=2,
        analyzer_total=4,
        target_started_at=70.0,
        target_index=1,
        analyzer_index=3,
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=70.0) == 90.0


def test_eta_is_unknown_until_progress_can_be_measured() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=4,
        target_started_at=70.0,
        analyzer_index=1,
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=70.0) is None


def test_eta_is_zero_once_every_target_finished() -> None:
    state = _state(
        phase=ProgressPhase.TARGET_COMPLETE,
        target_total=1,
        analyzer_total=1,
        completed_target_seconds=(10.0,),
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=90.0) == 0.0


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0:00"),
        (5, "0:05"),
        (65, "1:05"),
        (3661, "1:01:01"),
    ],
)
def test_duration_formatting(seconds: float, expected: str) -> None:
    assert progress_module._format_duration_seconds(seconds) == expected


def test_status_bar_renders_the_live_analysis_phase() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._active_job_started_at = time.monotonic() - 12
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.START,
                    target_total=2,
                    analyzer_total=2,
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.LOADING,
                    target_total=2,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_name="TargetA",
                    analyzer_index=1,
                    analyzer_total=2,
                    analyzer_name="Comment code",
                )
            )
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert "0%" in text
            assert "Target 1/2 TargetA" in text
            assert "analyzer 1/2 Comment code" in text
            assert "elapsed" in text
            assert "estimating" in text

    asyncio.run(_run())


def test_progress_loading_event_without_a_start_skips_the_start_message() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        written: list[str] = []

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._write_output = written.append
            app_instance._reset_analysis_progress()

            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.LOADING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            await pilot.pause()

            assert written == []
            assert app_instance._analysis_progress is not None

    asyncio.run(_run())


def test_status_bar_shows_a_plain_job_label_outside_analysis() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._active_job_label = "Generate Change Review"
            app_instance._active_job_started_at = time.monotonic() - 3
            app_instance._reset_analysis_progress()
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert "Running: Generate Change Review" in text
            assert "elapsed" in text

    asyncio.run(_run())


def test_status_bar_progress_is_empty_when_idle() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert str(app_instance.query_one("#status-progress").renderable) == ""

    asyncio.run(_run())


def test_percent_is_unknown_before_the_run_reports_any_work() -> None:
    assert progress_module._analysis_progress_percent(_state(phase=ProgressPhase.START)) is None


@pytest.mark.parametrize(
    "state_kwargs",
    [
        # The reported scope has no total, so there is nothing to extrapolate.
        {
            "phase": ProgressPhase.ANALYZING,
            "target_total": 0,
            "analyzer_total": 0,
            "analyzer_index": 2,
        },
        # The scope just started, so no elapsed time can be divided yet.
        {
            "phase": ProgressPhase.ANALYZING,
            "target_total": 0,
            "analyzer_total": 4,
            "project_wide_total": 4,
            "project_wide": True,
            "analyzer_index": 2,
        },
    ],
)
def test_eta_is_unknown_when_the_current_scope_has_no_measurable_progress(
    state_kwargs: dict[str, object],
) -> None:
    state = _state(**state_kwargs)

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=100.0) is None


def test_eta_for_project_wide_analyzers_ignores_target_padding() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=0,
        analyzer_total=0,
        project_wide_total=4,
        analyzer_index=3,
        project_wide=True,
    )

    assert progress_module._analysis_eta_seconds(state, now=130.0, run_started_at=100.0) == 30.0


@pytest.mark.parametrize(
    ("state_kwargs", "expected"),
    [
        (
            {"phase": ProgressPhase.START},
            "Starting analysis",
        ),
        (
            {
                "phase": ProgressPhase.LOADING,
                "target_total": 2,
                "target_index": 1,
                "target_name": "TargetA",
            },
            "Loading target 1/2 TargetA",
        ),
        (
            {
                "phase": ProgressPhase.ANALYZING,
                "target_total": 2,
                "target_index": 1,
                "target_name": "TargetA",
                "analyzer_total": 3,
                "analyzer_index": 2,
            },
            "Target 1/2 TargetA · analyzer 2/3",
        ),
        (
            {
                "phase": ProgressPhase.ANALYZING,
                "target_total": 2,
                "target_index": 1,
                "target_name": "TargetA",
                "analyzer_total": 3,
                "analyzer_index": 2,
                "analyzer_name": "Comment code",
            },
            "Target 1/2 TargetA · analyzer 2/3 Comment code",
        ),
        (
            {
                "phase": ProgressPhase.ANALYZING,
                "project_wide": True,
                "project_wide_total": 3,
                "analyzer_index": 1,
            },
            "Configuration-wide 1/3",
        ),
        (
            {
                "phase": ProgressPhase.ANALYZING,
                "project_wide": True,
                "project_wide_total": 3,
                "analyzer_index": 1,
                "analyzer_name": "Unused variables",
            },
            "Configuration-wide 1/3 Unused variables",
        ),
        (
            {
                "phase": ProgressPhase.TARGET_COMPLETE,
                "target_total": 2,
                "target_index": 1,
                "target_name": "TargetA",
            },
            "Completed target 1/2 TargetA",
        ),
    ],
)
def test_phase_text_describes_each_analysis_step(state_kwargs: dict[str, object], expected: str) -> None:
    assert progress_module._analysis_phase_text(_state(**state_kwargs)) == expected


def test_status_bar_omits_a_percent_until_the_run_reports_work() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(AnalysisProgressEvent(phase=ProgressPhase.START))
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text.startswith("estimating")
            assert "%" not in text
            assert "Starting analysis" in text
            assert "elapsed" in text

    asyncio.run(_run())


def test_status_bar_shows_a_known_eta_once_the_last_target_finishes() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._active_job_started_at = time.monotonic() - 5
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(phase=ProgressPhase.START, target_total=1, analyzer_total=2)
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.LOADING, target_total=1, target_index=1, target_name="TargetA"
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_total=1,
                    target_name="TargetA",
                    analyzer_total=2,
                    analyzer_index=1,
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.TARGET_COMPLETE,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert "99%" in text
            assert "~0:00 left" in text
            assert "Completed target 1/1 TargetA" in text

    asyncio.run(_run())


def test_target_completion_without_a_started_target_keeps_the_run_percent() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(phase=ProgressPhase.START, target_total=1, analyzer_total=2)
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.TARGET_COMPLETE,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert "0%" in text
            assert "estimating" in text
            assert "Completed target 1/1 TargetA" in text

    asyncio.run(_run())


def test_status_bar_refresh_stops_when_the_progress_widget_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query_error = NoMatches

    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._active_job_label = "Indexing"
            app_instance._active_job_started_at = time.monotonic() - 2
            app_instance._reset_analysis_progress()
            app_instance._status_progress_rendered = "previous"

            def _missing_widget(_selector: str, _expect_type: object | None = None) -> object:
                raise query_error("no progress widget")

            monkeypatch.setattr(app_instance, "query_one", _missing_widget)
            app_instance._refresh_status_progress()

            assert app_instance._status_progress_rendered == "previous"

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("target_total", "analyzer_total", "project_wide_total", "expected"),
    [
        (
            2,
            2,
            0,
            "Running 2 selected analyzers across 2 targets: 2 per target.",
        ),
        (
            1,
            1,
            0,
            "Running 1 selected analyzer across 1 target: 1 per target.",
        ),
        (
            0,
            0,
            1,
            "Running 1 selected analyzer: 1 configuration-wide.",
        ),
        (
            2,
            2,
            1,
            "Running 3 selected analyzers across 2 targets: 2 per target, 1 configuration-wide.",
        ),
        (
            0,
            0,
            0,
            "Running 0 selected analyzers.",
        ),
    ],
)
def test_analysis_start_message_describes_each_scope(
    target_total: int,
    analyzer_total: int,
    project_wide_total: int,
    expected: str,
) -> None:
    assert analysis_start_message(target_total, analyzer_total, project_wide_total) == expected


def test_start_event_writes_the_scope_aware_line_and_keeps_the_live_phases() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._busy = True
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.START,
                    target_total=2,
                    analyzer_total=2,
                    project_wide_total=1,
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.LOADING,
                    target_total=2,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_total=2,
                    target_index=1,
                    target_name="TargetA",
                    analyzer_total=2,
                    analyzer_index=1,
                )
            )
            await pilot.pause()

            target_text = str(app_instance.query_one("#status-progress").renderable)
            assert "Target 1/2 TargetA · analyzer 1/2" in target_text

            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    project_wide=True,
                    project_wide_total=1,
                    analyzer_index=1,
                )
            )
            await pilot.pause()

            wide_text = str(app_instance.query_one("#status-progress").renderable)
            assert "Configuration-wide 1/1" in wide_text
            assert (
                "Running 3 selected analyzers across 2 targets: 2 per target, 1 configuration-wide."
                in app_instance._session_output_lines
            )

    asyncio.run(_run())
