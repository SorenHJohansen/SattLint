# pyright: reportPrivateUsage=false
"""Live analysis progress in the shell's status bar."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from rich.cells import cell_len
from textual.css.query import NoMatches

from sattlint.application.progress_text import analysis_start_message
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase
from sattlint.core.timings import NamedTimings
from sattlint.runs import RunSummary, RunTimings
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

        async with app_instance.run_test(size=(170, 50)) as pilot:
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

        async with app_instance.run_test(size=(140, 50)) as pilot:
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


def test_configuration_wide_eta_uses_the_phase_start_not_the_run_start() -> None:
    # Two targets finished at 90 s. The first configuration-wide step took 10 s,
    # so the remaining two steps need about 20 s, not the whole run's time.
    state = _state(
        phase=ProgressPhase.ANALYZING,
        project_wide=True,
        project_wide_total=3,
        analyzer_index=2,
        project_wide_started_at=90.0,
        completed_target_seconds=(45.0, 45.0),
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=0.0) == 20.0


def test_a_prior_model_estimates_the_first_target_before_any_step_completes() -> None:
    model = progress_module._DurationModel(
        analyzer_seconds=(("variables", 20.0),),
        target_seconds=(("TargetA", 60.0),),
        median_target_seconds=60.0,
    )
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=1,
        analyzer_total=3,
        target_started_at=50.0,
        target_index=1,
        target_name="TargetA",
    )

    assert progress_module._analysis_eta_seconds(state, now=55.0, run_started_at=50.0, duration_model=model) == 55.0


def test_one_observed_step_averages_the_first_target_without_history() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=4,
        target_started_at=0.0,
        target_index=1,
        analyzer_index=2,
        target_step_seconds=(20.0,),
    )

    assert progress_module._analysis_eta_seconds(state, now=20.0, run_started_at=0.0) == 60.0


def test_a_step_longer_than_the_prior_never_produces_a_negative_eta() -> None:
    model = progress_module._DurationModel(
        analyzer_seconds=(("variables", 2.0),),
        target_seconds=(("TargetA", 4.0),),
        median_target_seconds=4.0,
    )
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=2,
        target_started_at=1.0,
        target_index=1,
        target_name="TargetA",
        analyzer_index=1,
    )

    assert progress_module._analysis_eta_seconds(state, now=30.0, run_started_at=0.0, duration_model=model) == 0.0


def test_estimating_text_shows_the_step_position_when_it_is_known() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=4,
        analyzer_index=1,
    )

    assert progress_module._estimating_text(state) == "estimating… step 1/4"


def test_duration_model_prefers_an_exact_selection_and_fills_missing_keys() -> None:
    newest = _summary_with_timings(
        "newest",
        selected=("variables",),
        analyzer_ms={"variables": 2000.0},
        target_load_ms={"TargetA": 500.0},
        target_total_ms={"TargetA": 1500.0},
    )
    exact = _summary_with_timings(
        "exact",
        selected=("variables", "timing"),
        analyzer_ms={"variables": 3000.0, "timing": 1000.0},
        target_load_ms={"TargetA": 100.0},
        target_total_ms={"TargetA": 900.0},
    )

    model = progress_module._duration_model_from_summaries(
        (newest, exact),
        ("variables", "timing"),
    )

    assert model is not None
    assert model.target_seconds_for("TargetA") == 1.0
    assert model.analyzer_seconds_for("variables") == 3.0
    assert model.analyzer_seconds_for("timing") == 1.0


def test_duration_model_uses_the_newest_overlap_and_fills_missing_keys() -> None:
    newest = _summary_with_timings(
        "newest",
        selected=("variables",),
        analyzer_ms={"variables": 2000.0},
        target_load_ms={"TargetA": 500.0},
        target_total_ms={"TargetA": 1500.0},
    )
    older = _summary_with_timings(
        "older",
        selected=("variables", "timing", "extra"),
        analyzer_ms={"variables": 9000.0, "timing": 1000.0},
        target_load_ms={"TargetB": 100.0},
        target_total_ms={"TargetB": 900.0},
    )

    model = progress_module._duration_model_from_summaries(
        (newest, older),
        ("variables", "timing"),
    )

    assert model is not None
    assert model.target_seconds_for("TargetA") == 2.0
    assert model.target_seconds_for("TargetB") is None
    assert model.analyzer_seconds_for("variables") == 2.0
    assert model.analyzer_seconds_for("timing") == 1.0


def test_duration_model_ignores_runs_without_an_overlapping_selection() -> None:
    summary = _summary_with_timings(
        "other",
        selected=("timing",),
        analyzer_ms={"timing": 1000.0},
    )

    assert progress_module._duration_model_from_summaries((summary,), ("variables",)) is None
    assert progress_module._duration_model_from_summaries((summary,), ()) is None


def test_duration_model_accessors_return_none_for_unknown_keys() -> None:
    model = progress_module._DurationModel(analyzer_seconds=(("a", 2.0), ("b", 4.0)))

    assert model.analyzer_seconds_for("missing") is None
    assert model.target_seconds_for("missing") is None
    assert model.average_analyzer_seconds() == 3.0
    assert progress_module._DurationModel().average_analyzer_seconds() is None


def test_configuration_wide_prior_uses_only_project_analyzer_durations() -> None:
    summary = _summary_with_timings(
        "mixed",
        selected=("fast", "slow"),
        analyzer_ms={"fast": 1000.0},
        project_analyzer_ms={"slow": 60_000.0, "unused": 5_000.0},
    )

    model = progress_module._duration_model_from_summaries((summary,), ("fast", "slow"))

    assert model is not None
    assert model.average_analyzer_seconds() == 1.0
    assert model.average_project_analyzer_seconds() == 60.0


def test_configuration_wide_eta_is_zero_once_every_step_completed() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        project_wide=True,
        project_wide_total=2,
        analyzer_index=3,
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=0.0) == 0.0


def test_configuration_wide_eta_uses_observed_steps_and_a_prior() -> None:
    state = _state(
        phase=ProgressPhase.ANALYZING,
        project_wide=True,
        project_wide_total=3,
        analyzer_index=2,
        project_wide_started_at=90.0,
        step_durations=(progress_module._StepDuration("wide", True, 10.0),),
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=0.0) == 20.0

    model = progress_module._DurationModel(analyzer_seconds=(("wide", 6.0),))

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=0.0, duration_model=model) == 16.0


def test_configuration_wide_eta_uses_a_prior_before_the_first_step() -> None:
    model = progress_module._DurationModel(analyzer_seconds=(("a", 10.0), ("b", 20.0)))
    state = _state(
        phase=ProgressPhase.ANALYZING,
        project_wide=True,
        project_wide_total=2,
        analyzer_index=1,
        project_wide_started_at=90.0,
    )

    assert progress_module._analysis_eta_seconds(state, now=100.0, run_started_at=0.0, duration_model=model) == 20.0


def test_loading_eta_uses_the_median_target_for_a_new_name() -> None:
    model = progress_module._DurationModel(median_target_seconds=50.0)
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=1,
        analyzer_total=1,
        target_started_at=10.0,
        target_index=1,
        target_name="New",
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 45.0


def test_loading_eta_uses_completed_targets_without_a_model_median() -> None:
    model = progress_module._DurationModel()
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=2,
        analyzer_total=1,
        target_started_at=10.0,
        target_index=2,
        target_name="New",
        completed_target_seconds=(20.0,),
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 15.0


def test_loading_eta_is_unknown_without_history() -> None:
    model = progress_module._DurationModel()
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=1,
        analyzer_total=1,
        target_started_at=10.0,
        target_index=1,
        target_name="New",
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) is None


def test_analyzing_eta_falls_back_to_the_prior_target_total() -> None:
    model = progress_module._DurationModel(
        target_seconds=(("TargetA", 20.0),),
        median_target_seconds=20.0,
    )
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=0,
        target_started_at=10.0,
        target_index=1,
        target_name="TargetA",
        analyzer_index=1,
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 15.0


def test_analyzing_eta_is_zero_when_the_last_step_is_in_flight() -> None:
    model = progress_module._DurationModel()
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=1,
        target_started_at=10.0,
        target_index=1,
        target_name="TargetA",
        analyzer_index=2,
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 0.0


def test_analyzing_eta_is_unknown_without_a_prior_or_observation() -> None:
    model = progress_module._DurationModel()
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=2,
        target_started_at=10.0,
        target_index=1,
        target_name="New",
        analyzer_index=1,
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) is None


def test_analyzing_eta_uses_the_model_analyzer_average_for_a_new_target() -> None:
    model = progress_module._DurationModel(analyzer_seconds=(("a", 5.0),))
    state = _state(
        phase=ProgressPhase.ANALYZING,
        target_total=1,
        analyzer_total=2,
        target_started_at=0.0,
        target_index=1,
        target_name="New",
        analyzer_index=1,
    )

    assert progress_module._analysis_eta_seconds(state, now=0.0, run_started_at=0.0, duration_model=model) == 10.0


def test_future_targets_without_an_estimate_return_none() -> None:
    model = progress_module._DurationModel()
    state = _state(phase=ProgressPhase.TARGET_COMPLETE, target_total=2)

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) is None


def test_future_targets_use_the_median_target_total() -> None:
    model = progress_module._DurationModel(median_target_seconds=30.0)
    state = _state(
        phase=ProgressPhase.LOADING,
        target_total=3,
        analyzer_total=1,
        target_started_at=10.0,
        target_index=1,
        target_name="New",
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 85.0


def test_the_configuration_wide_phase_is_added_from_the_prior_average() -> None:
    model = progress_module._DurationModel(analyzer_seconds=(("a", 5.0),), median_target_seconds=10.0)
    state = _state(
        phase=ProgressPhase.TARGET_COMPLETE,
        target_total=1,
        completed_target_seconds=(10.0,),
        project_wide_total=2,
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 10.0


def test_a_configuration_wide_phase_without_a_prior_adds_nothing() -> None:
    model = progress_module._DurationModel()
    state = _state(
        phase=ProgressPhase.TARGET_COMPLETE,
        target_total=1,
        completed_target_seconds=(10.0,),
        project_wide_total=2,
    )

    assert progress_module._analysis_eta_seconds(state, now=15.0, run_started_at=0.0, duration_model=model) == 0.0


def _summary_with_timings(
    run_id: str,
    *,
    selected: tuple[str, ...],
    analyzer_ms: dict[str, float] | None = None,
    project_analyzer_ms: dict[str, float] | None = None,
    target_load_ms: dict[str, float] | None = None,
    target_total_ms: dict[str, float] | None = None,
) -> RunSummary:
    return RunSummary(
        run_id=run_id,
        started_at="2026-12-09T10:00:00Z",
        finished_at="2026-12-09T10:01:00Z",
        project_tag="Demo",
        target_count=1,
        analyzer_count=len(selected),
        issue_count=0,
        cancelled=False,
        timings=RunTimings(
            total_duration_ms=60_000.0,
            target_load_ms=NamedTimings.of(target_load_ms or {}),
            target_total_ms=NamedTimings.of(target_total_ms or {}),
            analyzer_ms=NamedTimings.of(analyzer_ms or {}),
            project_analyzer_ms=NamedTimings.of(project_analyzer_ms or {}),
            selected_analyzers=selected,
        ),
    )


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

        async with app_instance.run_test(size=(170, 50)) as pilot:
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

        async with app_instance.run_test(size=(170, 50)) as pilot:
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
            assert "under a minute left" in text
            assert "Completed target 1/1 TargetA" in text
            assert "done about" in text

    asyncio.run(_run())


def test_target_completion_without_a_started_target_keeps_the_run_percent() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test(size=(170, 50)) as pilot:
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

        async with app_instance.run_test(size=(170, 50)) as pilot:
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


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "under a minute"),
        (59, "under a minute"),
        (60, "1 min"),
        (125, "2 min"),
        (3900, "1 h 05 min"),
        (7200, "2 h 00 min"),
    ],
)
def test_human_duration_phrase(seconds: float, expected: str) -> None:
    assert progress_module._format_human_duration(seconds) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "under a minute"),
        (59, "under a minute"),
        (60, "~1 min"),
        (125, "~2 min"),
    ],
)
def test_eta_phrase_omits_the_tilde_below_a_minute(seconds: float, expected: str) -> None:
    assert progress_module._eta_phrase(seconds) == expected


def test_expected_finish_clock_uses_local_time() -> None:
    assert progress_module._format_clock_time(0) == time.strftime("%H:%M", time.localtime(0))


def test_status_layout_refresh_tolerates_a_missing_status_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)

    def _missing_bar(*_args: object, **_kwargs: object) -> object:
        raise NoMatches("missing status bar")

    monkeypatch.setattr(app_instance, "query_one", _missing_bar)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)

    app_instance._refresh_status_layout(140)

    assert app_instance._status_medium is True


def _drive_long_analysis(app_instance: Any) -> None:
    app_instance._busy = True
    app_instance._active_job_started_at = time.monotonic() - 30
    app_instance._active_job_label = "Run selected analyzers"
    app_instance._reset_analysis_progress()
    app_instance._apply_analysis_progress(
        AnalysisProgressEvent(
            phase=ProgressPhase.START,
            target_total=1,
            analyzer_total=12,
        )
    )
    app_instance._apply_analysis_progress(
        AnalysisProgressEvent(
            phase=ProgressPhase.LOADING,
            target_total=1,
            target_index=1,
            target_name="A very long target name",
        )
    )
    app_instance._apply_analysis_progress(
        AnalysisProgressEvent(
            phase=ProgressPhase.ANALYZING,
            target_total=1,
            target_index=1,
            target_name="A very long target name",
            analyzer_total=12,
            analyzer_index=4,
            analyzer_name="A very long analyzer name",
        )
    )


def test_status_bar_compact_mode_hides_project_and_summary_at_120_columns() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["A very long target name"]},
        )

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            _drive_long_analysis(app_instance)
            app_instance._refresh_summary()
            await pilot.pause()

            progress = str(app_instance.query_one("#status-progress").renderable)
            assert app_instance.query_one("#status-bar").region.height == 1
            assert "%" in progress
            assert "3/12" in progress
            assert "min" in progress or "under a minute" in progress
            assert "A very long target name" not in progress
            assert cell_len(progress) <= app_instance.query_one("#status-progress").size.width
            assert app_instance.query_one("#status-project").display is False
            assert app_instance.query_one("#status-summary").display is False

    asyncio.run(_run())


def test_status_bar_medium_mode_keeps_project_and_summary_at_140_columns() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["A very long target name"]},
        )

        async with app_instance.run_test(size=(140, 50)) as pilot:
            await pilot.pause()
            _drive_long_analysis(app_instance)
            app_instance._refresh_summary()
            await pilot.pause()

            progress = str(app_instance.query_one("#status-progress").renderable)
            assert app_instance.query_one("#status-bar").region.height == 1
            assert app_instance._status_medium is True
            assert "Target 1/1" in progress
            assert "analyzer 4/12" in progress
            assert "A very long target name" not in progress
            assert cell_len(progress) <= app_instance.query_one("#status-progress").size.width
            assert app_instance.query_one("#status-project").display is True
            assert app_instance.query_one("#status-summary").display is True

            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    project_wide=True,
                    project_wide_total=2,
                    analyzer_index=1,
                )
            )
            await pilot.pause()
            wide = str(app_instance.query_one("#status-progress").renderable)
            assert "Configuration-wide 1/2" in wide

    asyncio.run(_run())


def test_status_bar_full_mode_keeps_names_at_170_columns() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["A very long target name"]},
        )

        async with app_instance.run_test(size=(170, 50)) as pilot:
            await pilot.pause()
            _drive_long_analysis(app_instance)
            app_instance._refresh_summary()
            await pilot.pause()

            progress = str(app_instance.query_one("#status-progress").renderable)
            assert app_instance.query_one("#status-bar").region.height == 1
            assert app_instance._status_medium is False
            assert "Target 1/1 A very long target name" in progress
            assert "analyzer 4/12 A very long analyzer name" in progress
            assert app_instance.query_one("#status-project").display is True
            assert app_instance.query_one("#status-summary").display is True

    asyncio.run(_run())


def test_resize_refreshes_the_status_bar_layout_both_ways() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["A very long target name"]},
        )

        async with app_instance.run_test(size=(170, 50)) as pilot:
            await pilot.pause()
            _drive_long_analysis(app_instance)
            app_instance._refresh_summary()
            await pilot.pause()
            assert "A very long target name" in str(app_instance.query_one("#status-progress").renderable)

            await pilot.resize_terminal(140, 50)
            await pilot.pause()
            assert app_instance._status_medium is True
            assert app_instance.query_one("#status-project").display is True
            progress = str(app_instance.query_one("#status-progress").renderable)
            assert "Target 1/1" in progress
            assert "A very long target name" not in progress

            await pilot.resize_terminal(120, 40)
            await pilot.pause()
            assert app_instance._status_compact is True
            assert app_instance.query_one("#status-project").display is False
            assert "Target 1/1" not in str(app_instance.query_one("#status-progress").renderable)

            await pilot.resize_terminal(170, 50)
            await pilot.pause()
            assert app_instance._status_compact is False
            assert app_instance._status_medium is False
            assert app_instance.query_one("#status-project").display is True
            assert "A very long target name" in str(app_instance.query_one("#status-progress").renderable)

    asyncio.run(_run())


def test_progress_segment_marks_a_requested_cancellation() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._cancel_requested = True
            app_instance._active_job_label = "Run selected analyzers"
            app_instance._active_job_started_at = time.monotonic() - 3
            app_instance._reset_analysis_progress()
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text.startswith("Cancelling")
            assert "Run selected analyzers" in text

    asyncio.run(_run())


def test_target_completion_saves_the_final_step_and_load_duration() -> None:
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
                    phase=ProgressPhase.LOADING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            await asyncio.sleep(0.01)
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                    analyzer_total=2,
                    analyzer_index=1,
                    analyzer_key="variables",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                    analyzer_total=2,
                    analyzer_index=2,
                    analyzer_key="timing",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.TARGET_COMPLETE,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                    analyzer_total=2,
                )
            )
            await pilot.pause()

            state = app_instance._analysis_progress
            assert state is not None
            assert [step.analyzer_key for step in state.step_durations] == ["variables", "timing"]
            assert all(step.seconds >= 0.0 for step in state.step_durations)
            assert len(state.target_step_seconds) == 2
            assert len(state.completed_target_seconds) == 1

    asyncio.run(_run())


def test_refresh_duration_model_drops_the_model_without_a_project() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._project_path = None
            app_instance._analysis_duration_model = progress_module._DurationModel(
                analyzer_seconds=(("variables", 1.0),),
            )

            app_instance._refresh_analysis_duration_model()

            assert app_instance._analysis_duration_model is None

    asyncio.run(_run())


def test_refresh_duration_model_reads_the_project_sidecars(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    summary = _summary_with_timings(
        "newest",
        selected=("variables",),
        analyzer_ms={"variables": 2000.0},
        target_load_ms={"TargetA": 500.0},
        target_total_ms={"TargetA": 1500.0},
    )

    def _stub_list_runs(**_kwargs: str) -> tuple[RunSummary, ...]:
        return (summary,)

    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._project_path = tmp_path / "demo.slproj"
            monkeypatch.setattr(progress_module, "list_runs", _stub_list_runs)
            monkeypatch.setattr(app_instance, "_selected_analyzer_keys", lambda: ("variables",))

            app_instance._refresh_analysis_duration_model()

            model = app_instance._analysis_duration_model
            assert model is not None
            assert model.target_seconds_for("TargetA") == 2.0

    asyncio.run(_run())


def test_compact_progress_reports_steps_while_estimating() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._active_job_started_at = time.monotonic()
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(AnalysisProgressEvent(phase=ProgressPhase.START))
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text == "estimating"

    asyncio.run(_run())


def test_full_progress_text_marks_a_requested_cancellation() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test(size=(140, 50)) as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._cancel_requested = True
            app_instance._active_job_started_at = time.monotonic()
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(AnalysisProgressEvent(phase=ProgressPhase.START))
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text.startswith("Cancelling")

    asyncio.run(_run())


def test_compact_progress_text_marks_a_requested_cancellation() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._cancel_requested = True
            app_instance._active_job_started_at = time.monotonic()
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(AnalysisProgressEvent(phase=ProgressPhase.START))
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text.startswith("Cancelling")

    asyncio.run(_run())


def test_progress_text_omits_elapsed_when_the_job_has_no_clock() -> None:
    app_instance = make_textual_app()
    app_instance._busy = True
    app_instance._active_job_label = "Indexing"
    app_instance._active_job_started_at = time.monotonic()
    app_instance._reset_analysis_progress()
    app_instance._active_job_text = lambda: "Indexing"
    app_instance._active_job_elapsed_text = lambda: None

    assert app_instance._analysis_progress_text() == "Running: Indexing"


def test_project_wide_steps_are_kept_apart_from_target_step_totals() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._busy = True
            app_instance._reset_analysis_progress()
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.START,
                    target_total=1,
                    analyzer_total=1,
                    project_wide_total=2,
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.LOADING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    target_total=1,
                    target_index=1,
                    target_name="TargetA",
                    analyzer_total=1,
                    analyzer_index=1,
                    analyzer_key="variables",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    project_wide=True,
                    project_wide_total=2,
                    analyzer_index=1,
                    analyzer_key="wide-a",
                )
            )
            app_instance._apply_analysis_progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    project_wide=True,
                    project_wide_total=2,
                    analyzer_index=2,
                    analyzer_key="wide-b",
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
            await pilot.pause()

            state = app_instance._analysis_progress
            assert state is not None
            assert [step.analyzer_key for step in state.step_durations] == ["variables", "wide-a", "wide-b"]
            assert len(state.target_step_seconds) == 1
            assert state.project_wide_started_at > 0.0

    asyncio.run(_run())


def test_receive_analysis_progress_marshals_the_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()

    def _call_now(
        callback: Callable[[AnalysisProgressEvent], None],
        event: AnalysisProgressEvent,
    ) -> None:
        callback(event)

    def _ignore_output(_text: str) -> None:
        return None

    monkeypatch.setattr(app_instance, "_call_on_ui", _call_now)
    monkeypatch.setattr(app_instance, "_write_output", _ignore_output)

    app_instance._receive_analysis_progress(AnalysisProgressEvent(phase=ProgressPhase.START, target_total=1))

    state = app_instance._analysis_progress
    assert state is not None
    assert state.phase is ProgressPhase.START


@pytest.mark.parametrize("size", [(120, 40), (140, 50), (170, 50)])
def test_progress_marks_cancellation_during_an_analysis(size: tuple[int, int]) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["A very long target name"]},
        )

        async with app_instance.run_test(size=size) as pilot:
            await pilot.pause()
            _drive_long_analysis(app_instance)
            app_instance._cancel_requested = True
            app_instance._refresh_status_progress()
            await pilot.pause()

            text = str(app_instance.query_one("#status-progress").renderable)
            assert text.startswith("Cancelling")

    asyncio.run(_run())
