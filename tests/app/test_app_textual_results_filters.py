# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Results view: severity, details, and the CLI-equivalent filters."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from sattlint import ui as app_textual
from sattlint.application.findings import AnalysisFinding
from sattlint.runs import RunAnalyzerRecord, RunModuleRecord, RunRecord, RunSummary, RunTargetRecord
from sattlint.ui import _app_textual_results as results_module
from sattlint.ui import _app_textual_shared as shared_module
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
)

__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def _findings_record() -> RunRecord:
    return RunRecord(
        run_id="run1",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="TargetA",
        project_path="/projects/test.slproj",
        targets=(
            RunTargetRecord(
                target_name="TargetA",
                module=RunModuleRecord(
                    name="TargetA",
                    kind="SingleModule",
                    children=(
                        RunModuleRecord(name="Charging", kind="FrameModule"),
                        RunModuleRecord(name="Idle", kind="SingleModule"),
                    ),
                ),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="unused",
                                message="spare is never read",
                                module_path=("TargetA", "Charging"),
                                severity="warning",
                                explanation="The declaration is never read after it is written.",
                                suggestion="Delete the declaration.",
                                file="programs/Demo.s",
                                line=12,
                            ),
                            AnalysisFinding(
                                kind="unused",
                                message="idle counter is never read",
                                module_path=("TargetA", "Idle"),
                                severity="warning",
                            ),
                        ),
                    ),
                    RunAnalyzerRecord(
                        key="patterns",
                        name="Pattern checks",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="magic_number",
                                message="magic number 2",
                                module_path=("TargetA", "Charging"),
                                severity="info",
                            ),
                        ),
                    ),
                    RunAnalyzerRecord(
                        key="dataflow",
                        name="Dataflow",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="dataflow.dead_overwrite",
                                message="overwritten before it is read",
                                module_path=("TargetA", "Charging"),
                                severity="error",
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )


def _many_findings_record(count: int = 200) -> RunRecord:
    findings = tuple(
        AnalysisFinding(
            kind="unused",
            message=f"spare {index} is never read",
            module_path=("TargetA", "Charging"),
            severity="warning",
            explanation=f"Explanation for spare {index}.",
            suggestion=f"Delete spare {index}.",
        )
        for index in range(count)
    )
    return RunRecord(
        run_id="run-many",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="TargetA",
        project_path="/projects/test.slproj",
        targets=(
            RunTargetRecord(
                target_name="TargetA",
                module=RunModuleRecord(
                    name="TargetA",
                    kind="SingleModule",
                    children=(RunModuleRecord(name="Charging", kind="FrameModule"),),
                ),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=findings,
                    ),
                ),
            ),
        ),
    )


def _install_record(monkeypatch: pytest.MonkeyPatch, record: RunRecord) -> RunSummary:
    summary = RunSummary.from_record(record)
    monkeypatch.setattr(results_module, "list_runs", lambda: (summary,))
    monkeypatch.setattr(results_module, "load_run", lambda run_id: record if run_id == record.run_id else None)
    return summary


def _open_results(monkeypatch: pytest.MonkeyPatch, record: RunRecord) -> Any:
    _install_record(monkeypatch, record)
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    app_instance._project_path = Path(str(record.project_path))
    return app_instance


def _select_module(app_instance: Any, name: str) -> None:
    tree = app_instance._results_tree_widget
    root = tree.root.children[0]
    node = next(child for child in root.children if child.label.plain.startswith(name))
    tree.select_node(node)


def test_results_report_shows_severity_and_reveals_explanation_and_suggestion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")
    record = _findings_record()

    async def _run() -> None:
        app_instance = _open_results(monkeypatch, record)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            _select_module(app_instance, "Charging")
            await pilot.pause()

            report = app_instance._results_findings_widget
            collapsed = report.renderable.plain
            assert "[warning]" in collapsed
            assert "[info]" in collapsed
            assert "[error]" in collapsed
            assert "Unused variable (1) [warning]" in collapsed
            assert "Magic number (1) [info]" in collapsed
            assert "Dead overwrite (1) [error]" in collapsed
            assert record.targets[0].analyzers[0].findings[0].explanation not in collapsed
            assert record.targets[0].analyzers[0].findings[0].suggestion not in collapsed

            report.action_toggle_details(0)
            await pilot.pause()

            expanded = report.renderable.plain
            assert "Why it matters: The declaration is never read after it is written." in expanded
            assert "Suggested fix: Delete the declaration." in expanded
            assert "Location: programs/Demo.s:12" in expanded

            report.action_toggle_details(0)
            await pilot.pause()
            assert "Why it matters:" not in report.renderable.plain

    asyncio.run(_run())


def test_results_analyzer_severity_and_module_filters_narrow_the_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")
    record = _findings_record()

    async def _run() -> None:
        app_instance = _open_results(monkeypatch, record)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            tree = app_instance._results_tree_widget
            root = tree.root.children[0]
            assert [child.label.plain for child in root.children] == [
                "Charging (FrameModule)",
                "Idle (SingleModule)",
            ]

            app_instance._apply_results_filter("analyzer", "patterns")
            await pilot.pause()
            root = tree.root.children[0]
            assert [child.label.plain for child in root.children] == ["Charging (FrameModule)"]
            _select_module(app_instance, "Charging")
            await pilot.pause()
            assert "Pattern checks" in app_instance._results_findings_widget.renderable.plain
            assert "Variable issues" not in app_instance._results_findings_widget.renderable.plain

            app_instance._clear_results_filters()
            await pilot.pause()
            app_instance._apply_results_filter("severity", "error")
            await pilot.pause()
            root = tree.root.children[0]
            assert [child.label.plain for child in root.children] == ["Charging (FrameModule)"]
            _select_module(app_instance, "Charging")
            await pilot.pause()
            report = app_instance._results_findings_widget.renderable.plain
            assert "Dead overwrite" in report
            assert "Magic number" not in report

            app_instance._clear_results_filters()
            await pilot.pause()
            app_instance._apply_results_filter("module", "TargetA.Idle")
            await pilot.pause()
            root = tree.root.children[0]
            assert [child.label.plain for child in root.children] == ["Idle (SingleModule)"]

    asyncio.run(_run())


def test_results_filter_that_matches_nothing_is_visible(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")
    record = _findings_record()

    async def _run() -> None:
        app_instance = _open_results(monkeypatch, record)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            app_instance._apply_results_filter("severity", "error")
            await pilot.pause()
            app_instance._apply_results_filter("analyzer", "patterns")
            await pilot.pause()

            tree = app_instance._results_tree_widget
            assert tree.show_root is True
            assert tree.root.label.plain == results_module._NO_FILTER_MATCH
            assert str(app_instance._results_findings_widget.renderable) == results_module._NO_FILTER_MATCH

            app_instance._clear_results_filters()
            await pilot.pause()
            assert results_module._NO_FILTER_MATCH not in str(app_instance._results_findings_widget.renderable)

    asyncio.run(_run())


def test_results_filter_rejects_an_unknown_severity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")
    record = _findings_record()

    async def _run() -> None:
        app_instance = _open_results(monkeypatch, record)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            app_instance._apply_results_filter("severity", "fatal")
            await pilot.pause()

            assert app_instance._results_filters().severity == ""
            assert any("Unknown severity 'fatal'" in line for line in app_instance._session_output_lines)

    asyncio.run(_run())


def test_details_toggle_reuses_the_rendered_report_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")
    record = _many_findings_record(200)

    async def _run() -> None:
        app_instance = _open_results(monkeypatch, record)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            _select_module(app_instance, "Charging")
            await pilot.pause()

            report = app_instance._results_findings_widget
            baseline_builds = report.build_count
            assert baseline_builds >= 1
            collapsed = report.renderable.plain
            assert "Explanation for spare 0." not in collapsed

            report.action_toggle_details(0)
            await pilot.pause()
            assert "Explanation for spare 0." in report.renderable.plain

            report.action_toggle_details(1)
            await pilot.pause()
            assert "Explanation for spare 1." in report.renderable.plain
            assert report.renderable.plain != collapsed
            # The model is built once per selection; every toggle reuses it.
            assert report.build_count == baseline_builds

    asyncio.run(_run())


def test_results_filter_keys_are_bound_and_documented() -> None:
    bindings = {key: action for key, action, _description in shared_module.APP_SHELL_BINDINGS}
    assert bindings["f"] == "filter_results_analyzer"
    assert bindings["s"] == "filter_results_severity"
    assert bindings["m"] == "filter_results_module"
    assert bindings["r"] == "clear_results_filters"

    help_text = "\n".join(results_module.results_filter_help_lines())
    assert "Results Filters" in help_text
    for key in ("  f ", "  s ", "  m ", "  r "):
        assert key in help_text
