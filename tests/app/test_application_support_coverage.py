"""Behavior of the application-layer support seams.

These tests pin the run-record assembly, result-record helpers, analysis
wrappers, and console glue that the checks pipeline reaches only on a single
branch: a corrupt configuration value, an unresolved or self-referencing module
type, a truncated failure list, and a run whose pause hook is absent.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

from sattlint.analyzers import registry as analyzer_registry
from sattlint.application import analyze as analyze_module
from sattlint.application import checks_records
from sattlint.application import output as output_module
from sattlint.application import project as project_application
from sattlint.application.checks_results import (
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    LoadFailureLog,
    TargetCompleteness,
    TargetLoadFailure,
    build_run_result,
)
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.parser_api import BasePicture, ModuleHeader, ModuleTypeDef, ModuleTypeInstance
from sattlint.project.support import LoadFailureDetail
from sattlint.runs import RunRecord, list_runs, save_run
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        (["Demo", "Lib"], "Demo, Lib"),
        (["Demo", "  "], "Demo"),
        ("Demo", ""),
        (None, ""),
    ],
)
def test_the_run_project_tag_joins_only_configured_names(targets: object, expected: str) -> None:
    cfg = cast(ConfigDict, {"analyzed_programs_and_libraries": targets})

    record = checks_records.build_run_record(ChecksRunResult(output_lines=()), cfg)

    assert record.project_tag == expected


def test_the_run_record_counts_the_output_it_stores() -> None:
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["analyzed_programs_and_libraries"] = ["Demo"]
    analyzer = ChecksAnalyzerResult(key="variables", name="Variable issues", status="completed")
    target = ChecksTargetResult(target_name="Demo", is_library=False, analyzers=(analyzer,))

    record = checks_records.build_run_record(
        ChecksRunResult(output_lines=("first", "second"), targets=(target,), selected_analyzers=("variables",)),
        cfg,
        started_at="2026-12-02T10:00:00Z",
        project_path="demo.slproj",
    )

    assert record.output_lines == ("first", "second")
    assert record.output_line_count == 2
    assert record.project_path == "demo.slproj"
    assert [(entry.target_name, entry.is_library) for entry in record.targets] == [("Demo", False)]
    assert record.targets[0].analyzers[0].key == "variables"


def test_the_run_record_keeps_the_recorded_durations() -> None:
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["analyzed_programs_and_libraries"] = ["Demo"]
    analyzer = ChecksAnalyzerResult(
        key="variables",
        name="Variable issues",
        status="completed",
        duration_ms=1250.0,
    )
    target = ChecksTargetResult(
        target_name="Demo",
        is_library=False,
        analyzers=(analyzer,),
        load_duration_ms=375.0,
    )

    record = checks_records.build_run_record(
        ChecksRunResult(output_lines=(), targets=(target,), selected_analyzers=("variables",)),
        cfg,
        started_at="2026-12-02T10:00:00Z",
    )

    assert record.targets[0].load_duration_ms == 375.0
    assert record.targets[0].analyzers[0].duration_ms == 1250.0
    assert record.selected_analyzers == ("variables",)


def test_a_disabled_history_with_an_invalid_limit_keeps_the_default_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: runs_dir)
    for index in range(2):
        save_run(
            RunRecord(
                run_id="",
                started_at=f"2026-12-0{index + 1}T10:00:00Z",
                finished_at=f"2026-12-0{index + 1}T10:05:00Z",
                project_tag="Demo",
            ),
            runs_dir=runs_dir,
        )
    # A limit of zero would delete both records; the invalid value must fall
    # back to the default retention instead of behaving like an explicit zero.
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["run_history"] = {"enabled": False, "limit": 0}

    stored = checks_records.persist_run_result(ChecksRunResult(output_lines=()), cfg, started_at="2026-12-03T10:00:00Z")

    assert stored is None
    assert len(list_runs(runs_dir=runs_dir)) == 2


def test_snapshot_module_tree_guards_unresolved_and_recursive_types() -> None:
    recursive = ModuleTypeDef(
        name="Widget",
        submodules=[ModuleTypeInstance(header=_header("Inner"), moduletype_name="Widget")],
    )
    root = BasePicture(
        header=_header("Root"),
        origin_lib="Lib",
        origin_file="Root.s",
        # The same definition object twice keeps one bucket entry.
        moduletype_defs=[recursive, recursive],
        submodules=[
            ModuleTypeInstance(header=_header("First"), moduletype_name="Widget"),
            ModuleTypeInstance(header=_header("Second"), moduletype_name="Widget"),
            ModuleTypeInstance(header=_header("Missing"), moduletype_name="Absent"),
        ],
    )

    graph = project_graph_from_pictures(
        {"Root": root},
        source_paths={"Root": Path("Root.s")},
        libraries={"Root": "Lib"},
    )
    root_picture = graph.program_for("Root")
    assert root_picture is not None

    snapshot = checks_records.snapshot_module_tree(root_picture, graph, "Root")

    assert [child.name for child in snapshot.children] == ["First", "Second", "Missing"]
    first, second, missing = snapshot.children
    # Both instances share one resolved definition and one cached lookup.
    assert first.moduletype_name == "Widget"
    assert second.moduletype_name == "Widget"
    assert [child.name for child in first.children] == ["Inner"]
    # The nested instance of the same type names the cycle guard's stop point.
    assert first.children[0].children == ()
    assert second.children == first.children
    # An unresolved type keeps the name it was invoked with and stays a leaf.
    assert missing.moduletype_name == "Absent"
    assert missing.children == ()


def test_target_completeness_starts_with_its_own_empty_counts() -> None:
    first = TargetCompleteness(target_name="First")
    second = TargetCompleteness(target_name="Second")

    assert first.suppressed_diagnostics == {}
    assert first.unavailable_libraries == ()
    assert first.from_cache is False

    first.suppressed_diagnostics["accepted_warning"] = 1

    assert second.suppressed_diagnostics == {}


@pytest.mark.parametrize(
    ("failed_target_count", "failure_count", "expected"),
    [
        (None, 2, 2),
        (7, 2, 7),
        (1, 2, 2),
    ],
)
def test_total_failed_targets_never_under_reports_the_stored_list(
    failed_target_count: int | None, failure_count: int, expected: int
) -> None:
    failures = tuple(
        TargetLoadFailure(target_name=f"Target{index}", message="load failed") for index in range(failure_count)
    )
    result = ChecksRunResult(output_lines=(), failures=failures, failed_target_count=failed_target_count)

    assert result.total_failed_targets == expected


def test_the_load_failure_log_keeps_the_typed_fields() -> None:
    log = LoadFailureLog()
    detail = LoadFailureDetail(message="Demo.s is unreadable", kind="read", path="programs/Demo.s", line=3, column=5)

    log.record("Demo", detail)

    assert log.snapshot() == (
        TargetLoadFailure(
            target_name="Demo",
            message="Demo.s is unreadable",
            kind="read",
            path="programs/Demo.s",
            line=3,
            column=5,
        ),
    )
    assert log.snapshot() is not log.snapshot()


def test_build_run_result_keeps_every_collected_field() -> None:
    analyzer = ChecksAnalyzerResult(key="variables", name="Variable issues", status="completed")
    target = ChecksTargetResult(target_name="Demo", is_library=False, analyzers=(analyzer,))
    failure = TargetLoadFailure(target_name="Other", message="load failed")
    completeness = TargetCompleteness(target_name="Demo", suppressed_diagnostics={"accepted": 2})

    result = build_run_result(
        output_lines=iter(["one", "two"]),
        targets=iter([target]),
        selected_analyzers=("variables",),
        cancelled=True,
        failures=(failure,),
        completeness=(completeness,),
    )

    assert result.output_lines == ("one", "two")
    assert result.targets == (target,)
    assert result.selected_analyzers == ("variables",)
    assert result.cancelled is True
    assert result.failures == (failure,)
    assert result.completeness == (completeness,)


def test_get_selectable_analyzers_matches_the_registry() -> None:
    assert [spec.key for spec in analyze_module.get_selectable_analyzers()] == [
        spec.key for spec in analyzer_registry.get_selectable_analyzers()
    ]


def test_no_analyzer_selection_message_sorts_the_offered_keys() -> None:
    message = analyze_module.no_analyzer_selection_message(["variables", "alarm-integrity"])

    assert message == (
        "No analyzers selected. Name at least one with --analyzer, or list the keys under 'analyzers' "
        "in the project file. Selectable analyzers: alarm-integrity, variables"
    )


def test_no_analyzer_selection_message_defaults_to_every_selectable_key() -> None:
    keys = ", ".join(analyzer_registry.get_selectable_analyzer_keys())

    assert analyze_module.no_analyzer_selection_message().endswith(f"Selectable analyzers: {keys}")


def test_run_checks_wires_the_project_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    sink: list[str] = []

    def fake_run_checks(cfg: ConfigDict, selected_keys: list[str] | None, **kwargs: object) -> None:
        captured["cfg"] = cfg
        captured["selected_keys"] = selected_keys
        captured.update(kwargs)

    monkeypatch.setattr(analyze_module.checks_module, "run_checks", fake_run_checks)
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))

    analyze_module.run_checks(
        cfg,
        ["variables"],
        use_cache=False,
        refresh_ast=True,
        project_path="demo.slproj",
        emit_output=sink.append,
    )

    assert captured["cfg"] is cfg
    assert captured["selected_keys"] == ["variables"]
    assert captured["iter_loaded_projects_fn"] is project_application.iter_loaded_projects
    assert captured["target_is_library_fn"] is project_application.target_is_library
    assert captured["use_cache"] is False
    assert captured["refresh_ast"] is True
    assert captured["project_path"] == "demo.slproj"
    emit_output = captured["emit_output"]
    assert callable(emit_output)
    emit_output("searching")
    assert sink == ["searching"]
    enabled = captured["get_enabled_analyzers_fn"]
    assert callable(enabled)
    assert enabled() is not None


def test_run_checks_result_returns_the_pipeline_result(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = ChecksRunResult(output_lines=("done",))
    captured: dict[str, object] = {}

    def fake_run_checks_result(cfg: ConfigDict, selected_keys: list[str] | None, **kwargs: object) -> ChecksRunResult:
        captured["cfg"] = cfg
        captured["selected_keys"] = selected_keys
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(analyze_module.checks_module, "run_checks_result", fake_run_checks_result)
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))

    result = analyze_module.run_checks_result(cfg, None, use_cache=False)

    assert result is expected
    assert captured["cfg"] is cfg
    assert captured["selected_keys"] is None
    assert captured["use_cache"] is False
    assert captured["refresh_ast"] is False


def test_collect_checks_result_passes_the_persistence_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = ChecksRunResult(output_lines=())
    captured: dict[str, object] = {}
    progress: list[str] = []

    def fake_collect(cfg: ConfigDict, selected_keys: list[str] | None, **kwargs: object) -> ChecksRunResult:
        captured["cfg"] = cfg
        captured["selected_keys"] = selected_keys
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(analyze_module.checks_module, "collect_run_checks_result", fake_collect)
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))

    result = analyze_module.collect_checks_result(cfg, ["variables"], persist_run=False)

    assert result is expected
    assert captured["cfg"] is cfg
    assert captured["selected_keys"] == ["variables"]
    assert captured["persist_run"] is False
    assert captured["progress"] is None
    assert progress == []


def test_run_with_live_status_publishes_the_status_and_returns_the_result(monkeypatch: pytest.MonkeyPatch) -> None:
    updates: list[str] = []

    @contextmanager
    def fake_live_status_line() -> Generator[Callable[[str], None]]:
        yield updates.append

    monkeypatch.setattr(output_module.console_module, "live_status_line", fake_live_status_line)

    result = output_module.run_with_live_status("Analyzing Demo", lambda: "done")

    assert result == "done"
    assert updates == ["Analyzing Demo"]


def test_analysis_cancellation_returns_to_the_menu_without_a_pause_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    monkeypatch.setattr(output_module, "emit_output", emitted.append)

    output_module.handle_analysis_cancellation(pause_fn=None)

    assert emitted == ["\nOperation canceled. Returning to the menu."]


def test_analysis_cancellation_waits_on_the_pause_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    paused: list[bool] = []
    monkeypatch.setattr(output_module, "emit_output", emitted.append)

    output_module.handle_analysis_cancellation(pause_fn=lambda: paused.append(True))

    assert emitted == ["\nOperation canceled. Returning to the menu."]
    assert paused == [True]
