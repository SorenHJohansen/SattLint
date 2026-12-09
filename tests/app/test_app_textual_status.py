# pyright: reportPrivateUsage=false
"""View-aware text for the shell's right-hand status segment."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.cells import cell_len

from sattlint.application.change_review import (
    ChangeReviewFailure,
    ChangeReviewOutcome,
    GeneratedChangeReview,
)
from sattlint.application.update_check import UpdateStatus
from sattlint.runs import RunRecord, RunSummary
from sattlint.ui import _app_textual_actions as actions_module
from sattlint.ui import _app_textual_status as status_module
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


def _fixed_clock(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(status_module, "time", SimpleNamespace(time=lambda: now.timestamp()))


def _analyzer_spec(key: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(key=key, name=name, description="", category="correctness")


def test_no_project_status_says_no_configuration_open() -> None:
    app_instance = make_textual_app(project=False)

    assert app_instance._status_text() == "No configuration open"


def test_analyze_status_counts_analyzers_targets_and_last_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        get_enabled_analyzers_fn=lambda: [_analyzer_spec("timing", "Timing")],
    )
    app_instance._active_view = "analyze"
    app_instance._analyze_selected_entry_ids = {"timing"}
    app_instance._selected_run_record = RunRecord(
        run_id="run-1",
        started_at="2026-12-09T10:58:00Z",
        finished_at="2026-12-09T11:00:00Z",
        project_tag="Root",
    )
    _fixed_clock(monkeypatch, datetime(2026, 12, 9, 13, 0, tzinfo=UTC))

    text = app_instance._status_text()

    assert text == "1 analyzer selected, 2 targets, last run 2 h 00 min ago"


def test_analyze_status_uses_a_stored_summary_when_no_run_is_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    app_instance._active_view = "analyze"
    app_instance._results_run_summaries = [
        RunSummary(
            run_id="run-2",
            started_at="2026-12-09T11:50:00Z",
            finished_at="2026-12-09T11:51:00Z",
            project_tag="Root",
            target_count=1,
            analyzer_count=1,
            issue_count=0,
            cancelled=False,
        )
    ]
    _fixed_clock(monkeypatch, datetime(2026, 12, 9, 12, 0, tzinfo=UTC))

    text = app_instance._status_text()

    assert "last run 9 min ago" in text


def test_analyze_status_reports_a_run_that_just_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    app_instance._active_view = "analyze"
    app_instance._selected_run_record = RunRecord(
        run_id="run-recent",
        started_at="2026-12-09T11:59:00Z",
        finished_at="2026-12-09T11:59:30Z",
        project_tag="Root",
    )
    _fixed_clock(monkeypatch, datetime(2026, 12, 9, 12, 0, tzinfo=UTC))

    assert "last run just now" in app_instance._status_text()


def test_results_status_describes_the_selected_run() -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "results"
    app_instance._selected_run_record = RunRecord(
        run_id="run-3",
        started_at="2026-12-09T14:20:00Z",
        finished_at="2026-12-09T14:22:00Z",
        project_tag="Root",
    )
    app_instance._results_acknowledged = frozenset({"a", "b"})

    text = app_instance._status_text()

    assert text == "12-09 14:22, 0 findings, 2 acknowledged, ok"


def test_results_status_without_a_selected_run() -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "results"
    app_instance._selected_run_record = None

    assert app_instance._status_text() == "No run selected"


@pytest.mark.parametrize(
    ("mode", "dirty", "expected"),
    [
        ("official", False, "2 targets, official mode"),
        ("draft", True, "2 targets, draft mode, unsaved changes"),
    ],
)
def test_setup_status_reports_targets_mode_and_dirty_state(mode: str, dirty: bool, expected: str) -> None:
    app_instance = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"], "mode": mode},
    )
    app_instance._active_view = "setup"
    app_instance._dirty = dirty

    assert app_instance._status_text() == expected


def test_settings_status_reports_the_saved_state(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "settings"
    app_instance._app_settings_unsaved = True
    assert app_instance._status_text() == "Unsaved changes"

    app_instance._app_settings_unsaved = False
    app_instance._update_status = UpdateStatus(
        current_version="1.0.0",
        latest_version=None,
        checked_at=None,
        update_available=False,
    )
    assert app_instance._status_text() == "Settings saved"

    _fixed_clock(monkeypatch, datetime(2026, 12, 9, 13, 0, tzinfo=UTC))
    app_instance._update_status = UpdateStatus(
        current_version="1.0.0",
        latest_version=None,
        checked_at=datetime(2026, 12, 9, 11, 0, tzinfo=UTC).timestamp(),
        update_available=False,
    )

    assert app_instance._status_text() == "Settings saved, checked 2 h 00 min ago"


def test_review_status_reports_outcome_and_output_folder() -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "output"
    assert app_instance._status_text() == "No review generated"

    output_dir = Path("/tmp/review-output")
    app_instance._last_review_output_dir = output_dir
    assert app_instance._status_text() == f"No review generated, output folder {output_dir}"

    app_instance._last_review_outcome = ChangeReviewOutcome(
        output_dir=output_dir,
        generated=(GeneratedChangeReview(target="TargetA", html_path=output_dir / "a.html"),),
        failures=(),
    )

    text = app_instance._status_text()

    assert "1 target generated" in text
    assert f"output folder {output_dir}" in text


def test_review_status_reports_failed_targets() -> None:
    app_instance = make_textual_app()
    app_instance._active_view = "output"
    app_instance._last_review_outcome = ChangeReviewOutcome(
        output_dir=Path("/tmp/review-output"),
        generated=(),
        failures=(ChangeReviewFailure(target="TargetA", message="unreadable"),),
    )

    text = app_instance._status_text()

    assert "0 targets generated" in text
    assert "1 target failed" in text


def test_status_falls_back_to_the_analyze_text_for_an_unknown_view() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    app_instance._active_view = "unknown"

    text = app_instance._status_text()

    assert "selected" in text
    assert "1 target" in text


def test_status_timestamp_parsing_handles_unreadable_text() -> None:
    assert status_module._timestamp_epoch("") is None
    assert status_module._timestamp_epoch("not a timestamp") is None


def test_status_module_plural_helper() -> None:
    assert status_module._plural(1, "target") == "target"
    assert status_module._plural(2, "target") == "targets"
    assert status_module._plural(0, "finding") == "findings"


def test_status_text_with_a_record_that_has_no_usable_timestamp() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    app_instance._active_view = "analyze"
    app_instance._selected_run_record = RunRecord(
        run_id="run-4",
        started_at="",
        finished_at="",
        project_tag="Root",
    )

    text = app_instance._status_text()

    assert "last run" not in text


def test_switching_views_repaints_the_status_summary() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.action_show_setup()
            await pilot.pause()
            summary = str(app_instance.query_one("#status-summary").renderable)
            assert "2 targets" in summary
            assert "official mode" in summary

            app_instance.action_show_settings()
            await pilot.pause()
            summary = str(app_instance.query_one("#status-summary").renderable)
            assert "Settings saved" in summary

    asyncio.run(_run())


def test_status_bar_keeps_project_and_view_context_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    long_name = "very-long-project-folder-name-that-exceeds-the-old-cap"

    def _long_project_name(_project: object) -> str:
        return long_name

    monkeypatch.setattr(actions_module, "_project_display_name", _long_project_name)

    async def _run() -> None:
        app_instance = make_textual_app()
        app_instance._active_view = "results"
        app_instance._selected_run_record = RunRecord(
            run_id="run-status",
            started_at="2026-12-09T14:20:00Z",
            finished_at="2026-12-09T14:22:00Z",
            project_tag="Root",
        )
        app_instance._results_acknowledged = frozenset()

        async with app_instance.run_test(size=(140, 50)) as pilot:
            await pilot.pause()
            app_instance._refresh_summary()
            await pilot.pause()

            project = app_instance.query_one("#status-project")
            summary = app_instance.query_one("#status-summary")
            assert str(project.renderable) == long_name
            assert cell_len(long_name) <= project.size.width
            assert cell_len(str(summary.renderable)) <= summary.size.width

            await pilot.resize_terminal(170, 50)
            await pilot.pause()

            assert cell_len(long_name) <= project.size.width
            assert cell_len(str(summary.renderable)) <= summary.size.width

    asyncio.run(_run())
