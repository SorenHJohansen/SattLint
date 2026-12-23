# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
import json
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import cast

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)

from sattlint import console as console_module
from sattlint.analyzers import registry as analyzer_registry_module
from sattlint.analyzers.framework import AnalysisContext, AnalyzerSpec, Issue, SimpleReport
from sattlint.application import (
    checks as checks_application,
)
from sattlint.application import (
    checks_execution,
    checks_records,
)
from sattlint.application import (
    output as output_module,
)
from sattlint.application.progress_text import analysis_start_message
from sattlint.application.project import LoadedProject
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core import profiling as profiling_module
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase
from sattlint.core.timings import PhaseTiming
from sattlint.project import loading as project_loading_module
from sattlint.project.support import LoadFailureDetail
from sattlint.reporting import target_report as analysis_reporting_module
from sattlint.runs import load_run
from tests.helpers import AnalysisGraphStub, named_object
from tests.helpers.parser_project_graph import project_graph_from_pictures

LoadedProjectParts = tuple[str, object, object]


def _loaded_projects(
    source: Callable[..., Iterable[LoadedProjectParts]],
) -> Callable[..., Iterator[LoadedProject]]:
    """Adapt a duck-typed target double to the loader callback seam.

    Each double stands in for a parsed picture and a project graph, so the
    approximation is stated once here instead of at every call site.
    """
    return cast(Callable[..., Iterator[LoadedProject]], source)


def test_snapshot_module_tree_includes_empty_modules_and_instance_children() -> None:
    def header(name: str) -> ModuleHeader:
        return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))

    template = ModuleTypeDef(
        name="InlineLager",
        submodules=[
            FrameModule(header=header("L1")),
            ModuleTypeInstance(header=header("UnitHeader1"), moduletype_name="UnitHeader"),
        ],
    )
    root = BasePicture(
        header=header("BasePicture"),
        origin_lib="AlphaLib",
        origin_file="AlphaLib.s",
        moduletype_defs=[template],
        submodules=[
            FrameModule(header=header("StartMaster"), submodules=[SingleModule(header=header("ChangeLog"))]),
            ModuleTypeInstance(header=header("InlineLager"), moduletype_name="InlineLager"),
        ],
    )

    beta_program = BasePicture(
        header=header("BetaProgram"),
        moduletype_defs=[ModuleTypeDef(name="UnitHeader", origin_lib="AlphaLib", origin_file="BetaProgram.x")],
    )
    graph = project_graph_from_pictures(
        {"BasePicture": root, "BetaProgram": beta_program},
        dependencies={"BasePicture": ("BetaProgram",)},
        source_paths={"BasePicture": Path("AlphaLib.s"), "BetaProgram": Path("BetaProgram.x")},
        libraries={"BasePicture": "AlphaLib", "BetaProgram": "AlphaLib"},
    )
    root_picture = graph.program_for("BasePicture")
    assert root_picture is not None
    snapshot = checks_records.snapshot_module_tree(root_picture, graph, "AlphaLib")

    assert snapshot.name == "AlphaLib:BasePicture"
    assert snapshot.kind == "SingleModule"
    assert [(child.name, child.kind, child.moduletype_name) for child in snapshot.children] == [
        ("StartMaster", "FrameModule", None),
        ("InlineLager", "", "InlineLager"),
    ]
    assert snapshot.children[0].children[0].name == "ChangeLog"
    assert [child.name for child in snapshot.children[1].children] == ["L1", "UnitHeader1"]
    assert snapshot.children[1].children[1].moduletype_name == "BetaProgram:UnitHeader"


def test_snapshot_module_tree_keeps_distinct_name_identities_apart() -> None:
    def header(name: str) -> ModuleHeader:
        return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))

    root = BasePicture(header=header("Straße"))
    graph = project_graph_from_pictures({"Straße": root})
    root_picture = graph.program_for("Straße")
    assert root_picture is not None

    same_identity = checks_records.snapshot_module_tree(root_picture, graph, "straße")
    other_identity = checks_records.snapshot_module_tree(root_picture, graph, "STRASSE")

    assert same_identity.name == "Straße"
    assert other_identity.name == "STRASSE:Straße"


def test_select_report_source_path_propagates_callback_type_error() -> None:
    with pytest.raises(TypeError, match="bad graph"):
        analysis_reporting_module.select_report_source_path(
            SimpleNamespace(origin_file="Root.s"),
            SimpleNamespace(),
            source_paths_for_current_target_fn=lambda *_args: (_ for _ in ()).throw(TypeError("bad graph")),
            unit_equal_fn=lambda left, right: left.casefold() == right.casefold(),
        )


def test_select_report_source_path_prefers_graph_root_origin_path() -> None:
    project_bp = named_object("Root")
    graph = AnalysisGraphStub(source_files={Path("fallback/Root.s")})
    graph.record_root_origin("Root", source_path=Path("preferred/Root.s"), library_name="Lib")

    selected = analysis_reporting_module.select_report_source_path(
        project_bp,
        graph,
        source_paths_for_current_target_fn=lambda *_args: {Path("fallback/Root.s"), Path("preferred/Root.s")},
        unit_equal_fn=lambda left, right: left.casefold() == right.casefold(),
    )

    assert selected == Path("preferred/Root.s")


def test_source_version_label_uses_graph_root_origin_when_source_path_missing() -> None:
    project_bp = named_object("Root")
    graph = AnalysisGraphStub()
    graph.record_root_origin("Root", source_path=Path("preferred/Root.z"), library_name="Lib")

    label = analysis_reporting_module.source_version_label(
        project_bp,
        graph,
        None,
        draft_source_suffixes=frozenset({".s", ".l"}),
        official_source_suffixes=frozenset({".x", ".z"}),
    )

    assert label == "official"


def test_select_report_source_path_prefers_configured_mode_suffix_on_equal_mtime(tmp_path: Path) -> None:
    draft = tmp_path / "Root.s"
    official = tmp_path / "Root.x"
    draft.touch()
    official.touch()

    draft_stat = draft.stat()
    os.utime(official, (draft_stat.st_atime, draft_stat.st_mtime))

    project_bp = named_object("Root")
    graph = AnalysisGraphStub()

    selected = analysis_reporting_module.select_report_source_path(
        project_bp,
        graph,
        source_paths_for_current_target_fn=lambda *_args: {draft, official},
        unit_equal_fn=lambda left, right: left.casefold() == right.casefold(),
        preferred_suffixes=frozenset({".s", ".l"}),
    )

    assert selected == draft


def test_run_checks_reports_no_matching_checks_and_pauses(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    pauses: list[str] = []

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["missing-check"],
        get_enabled_analyzers_fn=lambda: [SimpleNamespace(key="variables", name="Variables")],
        pause_fn=lambda: pauses.append("pause"),
    )

    assert any("No matching checks found" in line for line in lines)
    assert pauses == ["pause"]


def test_a_missing_configured_target_fails_only_that_target(tmp_path: Path) -> None:
    (tmp_path / "Good.s").write_text("", encoding="utf-8")
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["program_dir"] = str(tmp_path)
    cfg["analyzed_programs_and_libraries"] = ["Good", "Missing"]
    cfg["mode"] = "official"

    def _projects(
        *_args: object,
        failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
        **_kwargs: object,
    ) -> Iterator[tuple[str, object, object]]:
        assert failure_sink is not None
        failure_sink("Missing", LoadFailureDetail(message="Missing (not found)"))
        yield ("Good", named_object("Good"), AnalysisGraphStub(unavailable_libraries=set()))

    result = checks_application.collect_run_checks_result(
        cfg,
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(_projects),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
    )

    assert [target.target_name for target in result.targets] == ["Good"]
    assert [failure.target_name for failure in result.failures] == ["Missing"]
    assert not any("Self-check failed. Analysis aborted" in line for line in result.output_lines)
    assert any("--- Running checks ---" in line for line in result.output_lines)


def test_collect_run_checks_result_aborts_when_self_check_fails():
    run_calls: list[str] = []

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(unavailable_libraries=set()),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: False,
    )

    assert run_calls == []
    assert result.targets == ()
    assert result.selected_analyzers == ("state-inference",)
    assert any("Self-check failed. Analysis aborted" in line for line in result.output_lines)
    assert not any("Running checks" in line for line in result.output_lines)


def test_collect_run_checks_result_streams_each_line_while_the_run_is_in_progress():
    streamed: list[str] = []
    streamed_before_yield: list[str] = []

    def _projects(
        *_args: object, emit_output_fn: Callable[..., None] | None = None, **_kwargs: object
    ) -> Iterator[tuple[str, object, object]]:
        assert callable(emit_output_fn)
        emit_output_fn("Loading TargetA")
        streamed_before_yield.extend(streamed)
        yield ("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(_projects),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        emit_output=streamed.append,
    )

    assert any("--- Running checks ---" in line for line in streamed_before_yield)
    assert streamed == list(result.output_lines)


def test_collect_run_checks_result_runs_analyzers_when_self_check_passes():
    run_calls: list[str] = []

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(unavailable_libraries=set()),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert run_calls == ["run"]
    assert len(result.targets) == 1
    del result


class _SummaryTrackingReport:
    """A report that counts how often its human-readable summary is built."""

    def __init__(self, *, issues: list[Issue], summary_text: str) -> None:
        self.issues = issues
        self._summary_text = summary_text
        self.summary_calls = 0

    def summary(self) -> str:
        self.summary_calls += 1
        return self._summary_text


def _summary_report() -> _SummaryTrackingReport:
    return _SummaryTrackingReport(
        issues=[
            Issue(kind="unused", message="never read"),
            Issue(kind="unused", message="also never read"),
        ],
        summary_text="Report: Variable issues\nStatus: issues\nFindings:\n  - never read",
    )


def _collect_with_report(
    report: _SummaryTrackingReport,
    *,
    report_detail: checks_application.ReportDetail,
    lines: list[str],
) -> checks_application.ChecksRunResult:
    return checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["variables"],
        use_cache=False,
        persist_run=False,
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="variables",
                name="Variable issues",
                scope="per-run",
                run=lambda _context: report,
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        emit_output=lines.append,
        report_detail=report_detail,
    )


def test_collect_run_checks_result_summary_detail_writes_counts_not_the_body() -> None:
    report = _summary_report()
    lines: list[str] = []

    result = _collect_with_report(report, report_detail="summary", lines=lines)

    assert any("=== Variable issues (variables) ===" in line for line in lines)
    assert "Variable issues: 2 findings" in lines
    assert not any("Findings:" in line for line in lines)
    assert report.summary_calls == 0
    analyzer = result.targets[0].analyzers[0]
    assert analyzer.summary is None
    assert analyzer.issue_count == 2
    assert len(analyzer.findings) == 2


def test_collect_run_checks_result_summary_detail_keeps_a_failed_analyzer_summary() -> None:
    def _boom(_context: AnalysisContext) -> object:
        raise RuntimeError("boom")

    lines: list[str] = []
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["variables"],
        use_cache=False,
        persist_run=False,
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(key="variables", name="Variable issues", scope="per-run", run=_boom)
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        emit_output=lines.append,
        report_detail="summary",
    )

    analyzer = result.targets[0].analyzers[0]
    assert analyzer.status == "failed"
    assert analyzer.summary is not None
    assert any("Variable issues failed: RuntimeError" in line for line in lines)
    assert not any("Variable issues: 0 findings" in line for line in lines)


def test_collect_run_checks_result_full_detail_keeps_the_report_body() -> None:
    report = _summary_report()
    lines: list[str] = []

    result = _collect_with_report(report, report_detail="full", lines=lines)

    assert report.summary_calls == 1
    assert any("Findings:" in line for line in lines)
    summary_text = result.targets[0].analyzers[0].summary
    assert summary_text is not None
    assert "Findings:" in summary_text


def test_collect_run_checks_result_none_detail_keeps_only_the_headers() -> None:
    report = _summary_report()
    lines: list[str] = []

    result = _collect_with_report(report, report_detail="none", lines=lines)

    assert any("=== Variable issues (variables) ===" in line for line in lines)
    assert not any("Variable issues:" in line for line in lines)
    assert not any("Findings:" in line for line in lines)
    assert report.summary_calls == 0
    assert result.targets[0].analyzers[0].summary is None


def test_analyzer_summary_line_uses_singular_for_one_finding() -> None:
    assert checks_execution.analyzer_summary_line("Variable issues", 1) == "Variable issues: 1 finding"
    assert checks_execution.analyzer_summary_line("Variable issues", 2) == "Variable issues: 2 findings"


def test_run_checks_runs_selected_non_default_cli_exposed_analyzer(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))

    class MutableReport:
        def __init__(self) -> None:
            self.basepicture_name = "BasePicture"

        def summary(self) -> str:
            return f"state inference summary for {self.basepicture_name}"

    report = MutableReport()

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            load_stage_timings={"load_or_parse": 0.5},
                            graphics_load_timings={"correlate-picture-display": 0.125},
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: report,
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert any("State inference (state-inference)" in line for line in lines)
    assert any("state inference summary for TargetA" in line for line in lines)
    assert not any("state inference summary for BasePicture" in line for line in lines)


def test_run_checks_updates_live_status_for_active_analyzer(monkeypatch: pytest.MonkeyPatch):
    updates: list[str] = []

    class FakeLiveStatusLine:
        def __enter__(self) -> Callable[[str], None]:
            return updates.append

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> bool:
            return False

    monkeypatch.setattr(output_module, "emit_output", lambda _message: None)
    monkeypatch.setattr(console_module, "live_status_line", lambda: FakeLiveStatusLine())

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            load_stage_timings={"load_or_parse": 0.5},
                            graphics_load_timings={"correlate-picture-display": 0.125},
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(summary=lambda: "state inference summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert updates == ["Analyzing TargetA: State inference (state-inference)"]


def test_collect_run_checks_result_captures_target_and_analyzer_metadata():
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            load_stage_timings={},
                            graphics_load_timings={},
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(
                    summary=lambda: "state inference summary",
                    issues=[Issue(kind="unused", message="unused state")],
                    phase_timings=[{"phase": "plan", "duration_ms": 1.25}],
                ),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
    )

    assert result.cancelled is False
    assert result.selected_analyzers == ("state-inference",)
    assert result.output_lines[0] == "\n--- Running checks ---"
    assert len(result.targets) == 1

    target = result.targets[0]
    assert target.target_name == "TargetA"
    assert target.is_library is False
    assert len(target.analyzers) == 1

    analyzer = target.analyzers[0]
    assert analyzer.key == "state-inference"
    assert analyzer.name == "State inference"
    assert analyzer.status == "completed"
    assert analyzer.summary == "state inference summary"
    assert analyzer.report_kind == "SimpleNamespace"
    assert analyzer.issue_count == 1
    assert analyzer.phase_timings_ms == (PhaseTiming(phase="plan", duration_ms=1.25),)


def test_collect_run_checks_result_runs_icf_once_as_whole_run_target(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, int] = {"n": 0}

    def _fake_icf(context: AnalysisContext) -> SimpleReport:
        calls["n"] += 1
        return SimpleReport(
            name="ICF configuration",
            issues=[Issue(kind="icf.unresolved_path", message="Program.icf:1: unresolved path")],
        )

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["icf"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(unavailable_libraries=set()),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="icf",
                name="ICF configuration",
                scope="per-run",
                run=_fake_icf,
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
    )

    assert calls["n"] == 1
    assert result.selected_analyzers == ("icf",)

    icf_targets = [target for target in result.targets if target.target_name == "ICF configuration"]
    assert len(icf_targets) == 1

    analyzer = icf_targets[0].analyzers[0]
    assert analyzer.key == "icf"
    assert analyzer.status == "completed"
    assert analyzer.issue_count == 1
    assert analyzer.report_kind == "SimpleReport"


def test_active_report_versions_include_all_enabled_analyzers_and_reserved_entries() -> None:
    enabled = cast(
        list[AnalyzerSpec],
        [
            SimpleNamespace(key="state-inference", version="v1"),
            SimpleNamespace(key="variables"),
        ],
    )

    assert checks_application._active_report_versions(enabled) == {
        "state-inference": "v1",
        "variables": None,
        "@target-completeness": None,
        "@target-presentation": None,
    }


def test_per_run_only_selection_constructs_the_report_cache_with_active_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_create(_cfg: ConfigDict, **kwargs: object) -> None:
        captured.append(kwargs)
        return None

    monkeypatch.setattr(checks_application.report_cache_module, "create_analysis_report_cache", fake_create)

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["program-loader-probe"],
        use_cache=True,
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="program-loader-probe",
                name="Program loader probe",
                scope="per-run",
                version="v1",
                run=lambda _context: SimpleReport(name="Program loader probe"),
            ),
            SimpleNamespace(
                key="variables",
                name="Variable issues",
                scope="per-target",
                version="v2",
                run=lambda _context: SimpleReport(name="Variable issues"),
            ),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.targets
    assert captured
    assert captured[0]["analyzer_versions"] == {
        "program-loader-probe": "v1",
        "variables": "v2",
        "@target-completeness": None,
        "@target-presentation": None,
    }


def test_collect_run_checks_result_binds_the_program_loader_for_per_run_analyzers() -> None:
    captured: list[AnalysisContext] = []

    def _capture(context: AnalysisContext) -> SimpleReport:
        captured.append(context)
        return SimpleReport(name="Program loader probe")

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["program-loader-probe"],
        use_cache=False,
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="program-loader-probe",
                name="Program loader probe",
                scope="per-run",
                run=_capture,
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.cancelled is False
    assert len(captured) == 1
    assert captured[0].program_ast_loader is project_loading_module.load_program_ast
    assert captured[0].program_ast_batch_loader is project_loading_module.load_program_asts


def test_run_checks_selection_is_exact_and_drops_unregistered_keys(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    run_order: list[str] = []
    shared_ids: list[int] = []

    def _report(name: str):
        return SimpleNamespace(summary=lambda: name, issues=[])

    def _variables_run(context: AnalysisContext):
        run_order.append("variables")
        shared_ids.append(id(context.shared_artifacts))
        assert context.shared_artifacts is not None
        return _report("variables summary")

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["variables", "sattline-semantics"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            load_stage_timings={"load_or_parse": 0.5},
                            graphics_load_timings={"correlate-picture-display": 0.125},
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(key="variables", name="Variable issues", run=_variables_run),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert run_order == ["variables"]
    assert len(set(shared_ids)) == 1
    assert any("variables summary" in line for line in lines)


def test_run_checks_writes_target_profiling_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    profile_path = tmp_path / "profile.jsonl"
    monkeypatch.setattr(output_module, "emit_output", lambda _message: None)
    monkeypatch.setenv("SATTLINT_PROFILE", "1")
    monkeypatch.setattr(profiling_module, "profiling_log_path", lambda: tmp_path / "profile.jsonl")

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference", "variables"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        SimpleNamespace(header=SimpleNamespace(name="TargetA")),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            load_stage_timings={"load_or_parse": 0.5},
                            graphics_load_timings={"correlate-picture-display": 0.125},
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(
                    summary=lambda: "state inference summary",
                    phase_timings=[
                        {"phase": "collect", "duration_ms": 1.25},
                        {"phase": "report", "duration_ms": 2.5},
                    ],
                ),
            ),
            SimpleNamespace(
                key="variables",
                name="Variable issues",
                run=lambda _context: SimpleNamespace(summary=lambda: "variables summary"),
            ),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    events = [json.loads(line) for line in profile_path.read_text(encoding="utf-8").splitlines()]

    assert len(events) == 1
    assert events[0]["kind"] == "sattlint.app.profile"
    assert events[0]["operation"] == "checks"
    assert events[0]["target_name"] == "TargetA"
    assert events[0]["success"] is True
    assert events[0]["payload"]["selected_analyzers"] == ["state-inference", "variables"]
    assert set(events[0]["payload"]["analyzer_timings_ms"]) == {"variables", "state-inference"}
    assert events[0]["payload"]["analyzer_phase_timings_ms"] == {
        "state-inference": [
            {"phase": "collect", "duration_ms": 1.25},
            {"phase": "report", "duration_ms": 2.5},
        ]
    }
    assert events[0]["payload"]["analyzer_phase_bottleneck"] == {
        "kind": "analyzer-phase",
        "name": "report",
        "duration_ms": 2.5,
        "analyzer_key": "state-inference",
    }
    assert events[0]["payload"]["bottleneck_kind"] == "analyzer-phase"
    assert events[0]["payload"]["stage_timings_ms"] == {"load_or_parse": 500.0}
    assert events[0]["payload"]["graphics_timings_ms"] == {"correlate-picture-display": 125.0}


def test_run_checks_uses_cached_report_when_available(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    run_calls: list[str] = []
    load_keys: list[str] = []
    validate_calls: list[tuple[object, bool]] = []
    save_calls: list[tuple[str, object, frozenset[Path]]] = []

    class MutableReport:
        def __init__(self, name: str) -> None:
            self.basepicture_name = name
            self.issues: list[object] = []

        def summary(self) -> str:
            return f"state inference summary for {self.basepicture_name}"

    cached_report = MutableReport("BasePicture")

    class FakeReportCache:
        def __init__(self, cache_dir: Path):
            assert cache_dir == Path("report-cache-dir")

        def prune_stale_analyzers(self, _analyzer_versions: Mapping[str, str | None]) -> int:
            return 0

        def load(self, key: str) -> dict[str, object]:
            load_keys.append(key)
            return {"report": cached_report}

        def validate(self, payload: object, *, fast: bool = False) -> bool:
            validate_calls.append((payload, fast))
            return True

        def save(
            self,
            key: str,
            *,
            report: object,
            files: Iterable[Path],
            presented: bool = False,
            snapshot: object = None,
        ) -> bool:
            del presented, snapshot
            save_calls.append((key, report, frozenset(files)))
            return True

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))
    monkeypatch.setattr(checks_application, "AnalysisReportCache", FakeReportCache)
    monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: Path("report-cache-dir"))
    monkeypatch.setattr(
        checks_application,
        "compute_analysis_report_cache_key",
        lambda project_key, analyzer_key, **_kwargs: f"{project_key}:{analyzer_key}",
    )

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({Path("programs/TargetA.s")}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or MutableReport("Live"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert run_calls == []
    assert load_keys == ["project-key:state-inference"]
    # A load only returns an entry its manifest has already proven, so the hit
    # path does not check the snapshot a second time.
    assert validate_calls == []
    assert save_calls == []
    assert any("state inference summary for TargetA" in line for line in lines)


def test_run_checks_rebuilds_report_cache_when_cached_payload_is_stale(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    lines: list[str] = []
    run_calls: list[str] = []
    load_keys: list[str] = []
    save_calls: list[tuple[str, object, frozenset[Path]]] = []
    # The cache only stores an entry it can prove against the files it read, so
    # the manifest must name something that exists.
    manifest_file = tmp_path / "TargetA.s"
    manifest_file.write_text("code", encoding="utf-8")

    class MutableReport:
        def __init__(self, name: str) -> None:
            self.basepicture_name = name
            self.issues: list[object] = []

        def summary(self) -> str:
            return f"state inference summary for {self.basepicture_name}"

    class FakeReportCache:
        def __init__(self, cache_dir: Path):
            assert cache_dir == Path("report-cache-dir")

        def prune_stale_analyzers(self, _analyzer_versions: Mapping[str, str | None]) -> int:
            return 0

        def load(self, key: str) -> dict[str, object] | None:
            # A stale entry is one the cache refuses to return at all, so the
            # load is a miss and the analyzer has to run.
            load_keys.append(key)
            return None

        def validate(self, payload: object, *, fast: bool = False) -> bool:
            del payload, fast
            return False

        def save(
            self,
            key: str,
            *,
            report: object,
            files: Iterable[Path],
            presented: bool = False,
            snapshot: object = None,
        ) -> bool:
            del presented, snapshot
            save_calls.append((key, report, frozenset(files)))
            return True

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))
    monkeypatch.setattr(checks_application, "AnalysisReportCache", FakeReportCache)
    monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: Path("report-cache-dir"))
    monkeypatch.setattr(
        checks_application,
        "compute_analysis_report_cache_key",
        lambda project_key, analyzer_key, **_kwargs: f"{project_key}:{analyzer_key}",
    )

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({manifest_file}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or MutableReport("Live"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert run_calls == ["run"]
    assert load_keys == ["project-key:state-inference"]
    assert save_calls == [
        (
            "project-key:state-inference",
            save_calls[0][1],
            frozenset({manifest_file}),
        )
    ]
    assert any("state inference summary for TargetA" in line for line in lines)


def test_run_checks_passes_analysis_settings_to_the_report_cache_key(monkeypatch: pytest.MonkeyPatch):
    captured: list[object] = []

    class FakeReportCache:
        def __init__(self, _cache_dir: Path):
            return None

        def prune_stale_analyzers(self, _analyzer_versions: Mapping[str, str | None]) -> int:
            return 0

        def load(self, _key: str) -> None:
            return None

        def validate(self, _payload: object, *, fast: bool = False) -> bool:
            del fast
            return False

        def save(self, _key: str, *, report: object, files: Iterable[Path]) -> bool:
            del report, files
            return True

    def key_fn(project_key: str, analyzer_key: str, **kwargs: object):
        captured.append(kwargs.get("analysis_settings"))
        return f"{project_key}:{analyzer_key}"

    monkeypatch.setattr(checks_application, "AnalysisReportCache", FakeReportCache)
    monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: Path("report-cache-dir"))
    monkeypatch.setattr(checks_application, "compute_analysis_report_cache_key", key_fn)

    cache_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cache_cfg["analysis"]["fan_in_out_threshold"] = 7

    checks_application.collect_run_checks_result(
        cache_cfg,
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({Path("programs/TargetA.s")}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert captured == [{"fan_in_out_threshold": 7}]


def test_module_tree_is_built_only_when_explicitly_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[str] = []

    def fake_snapshot(_bp: object, _graph: object, _target: str) -> SimpleNamespace:
        built.append(_target)
        return SimpleNamespace(name=_target)

    monkeypatch.setattr(checks_execution, "snapshot_module_tree", fake_snapshot)
    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: None)

    def run(persist: bool, *, build_tree: bool) -> None:
        checks_application.collect_run_checks_result(
            ConfigDict(**deepcopy(DEFAULT_CONFIG)),
            ["state-inference"],
            iter_loaded_projects_fn=_loaded_projects(
                lambda *_args, **_kwargs: iter(
                    [
                        (
                            "TargetA",
                            BasePicture(
                                header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))
                            ),
                            AnalysisGraphStub(),
                        )
                    ]
                ),
            ),
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="state-inference",
                    name="State inference",
                    run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
                )
            ],
            target_is_library_fn=lambda *_args, **_kwargs: False,
            self_check_fn=lambda _cfg: True,
            persist_run=persist,
            build_module_tree=build_tree,
        )

    run(False, build_tree=False)
    assert built == []

    # Persisting a run no longer implies building a module tree.
    run(True, build_tree=False)
    assert built == []

    run(False, build_tree=True)
    assert built == ["TargetA"]


def test_collect_run_checks_result_records_loader_failures_as_text():
    def iterator(
        _cfg: ConfigDict,
        *,
        failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
        emit_output_fn: Callable[..., None] | None = None,
        **_kwargs: object,
    ):
        assert failure_sink is not None
        assert emit_output_fn is not None
        failure_sink("Broken", LoadFailureDetail("root failed"))
        emit_output_fn(RuntimeError("boom"))
        return iter(())

    loader_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    loader_cfg["analyzed_programs_and_libraries"] = ["Broken"]

    result = checks_application.collect_run_checks_result(
        loader_cfg,
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(iterator),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert [(failure.target_name, failure.message) for failure in result.failures] == [("Broken", "root failed")]
    assert "\n".join(result.output_lines).endswith("boom")


def test_collect_run_checks_result_forwards_refresh_ast_to_project_loading(monkeypatch: pytest.MonkeyPatch):
    seen: list[bool] = []

    def iterator(_cfg: ConfigDict, *, refresh_ast: bool = False, **_kwargs: object):
        seen.append(refresh_ast)
        return iter(())

    checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        refresh_ast=True,
        iter_loaded_projects_fn=_loaded_projects(iterator),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert seen == [True]


def test_disabling_the_report_cache_leaves_the_parsed_graph_cached(monkeypatch: pytest.MonkeyPatch):
    """``--no-cache`` discards analyzer reports, not the parsed project graph."""
    seen: list[bool] = []

    def iterator(_cfg: ConfigDict, *, refresh_ast: bool = False, **_kwargs: object):
        seen.append(refresh_ast)
        return iter(())

    checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(iterator),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert seen == [False]


def test_collect_run_checks_result_does_not_prune_when_save_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    spec = analyzer_registry_module.get_selectable_analyzers()[0]

    def fail_save(*_args: object, **_kwargs: object):
        raise OSError("disk full")

    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: tmp_path / "runs")
    monkeypatch.setattr(checks_records, "save_run", fail_save)
    monkeypatch.setattr(
        checks_records, "prune_unreadable_runs", lambda *_args, **_kwargs: pytest.fail("must not prune")
    )

    prune_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    prune_cfg["analyzed_programs_and_libraries"] = ["Demo"]

    result = checks_application.collect_run_checks_result(
        prune_cfg,
        [spec.key],
        use_cache=False,
        persist_run=True,
        iter_loaded_projects_fn=_loaded_projects(lambda *_args, **_kwargs: iter(())),
        get_enabled_analyzers_fn=lambda: [spec],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.run_id is None


def test_collect_run_checks_result_exposes_failed_per_run_analyzer() -> None:
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["icf"],
        iter_loaded_projects_fn=_loaded_projects(lambda *_args, **_kwargs: iter(())),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="icf",
                name="ICF configuration",
                scope="per-run",
                run=lambda _context: (_ for _ in ()).throw(RuntimeError("boom")),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.targets[0].is_pseudo is True
    assert [(failure.analyzer_name, failure.target_name) for failure in result.analyzer_failures] == [
        ("ICF configuration", "ICF configuration")
    ]


def test_collect_run_checks_result_keeps_running_when_report_cache_is_unusable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    blocked_cache = tmp_path / "blocked-cache"
    blocked_cache.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: blocked_cache)

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        use_cache=True,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({Path("programs/TargetA.s")}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert len(result.targets) == 1
    assert result.targets[0].analyzers[0].status == "completed"


def test_run_checks_bypasses_report_cache_when_use_cache_disabled(monkeypatch: pytest.MonkeyPatch):
    run_calls: list[str] = []

    class ForbiddenReportCache:
        def __init__(self, _cache_dir: Path) -> None:
            pytest.fail("report cache should be bypassed when use_cache is false")

    monkeypatch.setattr(checks_application, "AnalysisReportCache", ForbiddenReportCache)

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({Path("programs/TargetA.s")}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert run_calls == ["run"]


def test_run_checks_bypasses_report_cache_when_debug_enabled(monkeypatch: pytest.MonkeyPatch):
    run_calls: list[str] = []

    class ForbiddenReportCache:
        def __init__(self, _cache_dir: Path) -> None:
            pytest.fail("report cache should be bypassed when debug is true")

    monkeypatch.setattr(checks_application, "AnalysisReportCache", ForbiddenReportCache)

    debug_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    debug_cfg["debug"] = True

    checks_application.run_checks(
        debug_cfg,
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(
                            unavailable_libraries=set(),
                            analysis_cache_key="project-key",
                            analysis_manifest_files=frozenset({Path("programs/TargetA.s")}),
                        ),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: run_calls.append("run") or SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=None,
    )

    assert run_calls == ["run"]


def test_run_checks_handles_keyboard_interrupt_and_pauses(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    pauses: list[str] = []

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))

    checks_application.run_checks(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        named_object("TargetA"),
                        AnalysisGraphStub(),
                    )
                ]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: (_ for _ in ()).throw(KeyboardInterrupt()),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=lambda: pauses.append("pause"),
    )

    assert any("Operation canceled. Returning to the menu." in line for line in lines)
    assert pauses == ["pause"]


def test_run_checks_result_returns_structured_result_and_persists_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emitted: list[str] = []
    monkeypatch.setattr(output_module, "emit_output", lambda message: emitted.append(str(message)))
    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: tmp_path)

    report = SimpleNamespace(
        summary=lambda: "state inference summary",
        issues=[
            Issue(
                kind="unused",
                message="declared but never read",
                module_path=["TargetA"],
            )
        ],
    )

    result = checks_application.run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", SimpleNamespace(header=SimpleNamespace(name="TargetA")), AnalysisGraphStub())]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(key="state-inference", name="State inference", run=lambda _context: report)
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
    )

    assert result.selected_analyzers == ("state-inference",)
    assert result.targets[0].analyzers[0].status == "completed"
    assert result.targets[0].analyzers[0].findings[0].kind == "unused"
    assert result.targets[0].analyzers[0].findings[0].module_path == ("TargetA",)
    assert any("state inference summary" in line for line in emitted)
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_collect_run_checks_result_returns_the_partial_target_when_an_analyzer_is_cancelled() -> None:
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["first", "second"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", SimpleNamespace(header=SimpleNamespace(name="TargetA")), AnalysisGraphStub())]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="first",
                name="First",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "first summary"),
            ),
            SimpleNamespace(
                key="second",
                name="Second",
                run=lambda _context: (_ for _ in ()).throw(KeyboardInterrupt()),
            ),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.cancelled is True
    assert len(result.targets) == 1
    assert [(analyzer.key, analyzer.status) for analyzer in result.targets[0].analyzers] == [
        ("first", "completed"),
        ("second", "cancelled"),
    ]
    assert result.targets[0].analyzers[1].duration_ms is not None
    assert any("first summary" in line for line in result.output_lines)


def test_collect_run_checks_result_keeps_completed_per_run_results_when_cancelled() -> None:
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["first-run", "second-run"],
        use_cache=False,
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="first-run",
                name="First run",
                scope="per-run",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "first run summary"),
            ),
            SimpleNamespace(
                key="second-run",
                name="Second run",
                scope="per-run",
                run=lambda _context: (_ for _ in ()).throw(KeyboardInterrupt()),
            ),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.cancelled is True
    assert [target.target_name for target in result.targets] == ["First run"]
    assert [(analyzer.key, analyzer.status) for analyzer in result.targets[0].analyzers] == [("first-run", "completed")]
    assert any("first run summary" in line for line in result.output_lines)


def test_per_target_analyzer_raise_is_reported_as_analyzer_failure() -> None:
    def _explode(_context: AnalysisContext):
        raise RuntimeError("boom")

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", SimpleNamespace(header=SimpleNamespace(name="TargetA")), AnalysisGraphStub())]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [SimpleNamespace(key="state-inference", name="State inference", run=_explode)],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.targets[0].analyzers[0].status == "failed"
    summary = result.targets[0].analyzers[0].summary or ""
    assert summary == "State inference failed: RuntimeError"
    assert "boom" not in summary
    assert [(failure.analyzer_name, failure.target_name) for failure in result.analyzer_failures] == [
        ("State inference", "TargetA")
    ]


def test_failed_analyzer_still_saves_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(checks_records, "get_runs_dir_or_none", lambda: tmp_path / "runs")
    monkeypatch.setattr(checks_records, "prune_unreadable_runs", lambda *_args, **_kwargs: None)

    def _explode(_context: AnalysisContext):
        raise RuntimeError("boom")

    loaded = SimpleNamespace(header=SimpleNamespace(name="TargetA"))
    persist_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    persist_cfg["analyzed_programs_and_libraries"] = ["TargetA"]

    result = checks_application.collect_run_checks_result(
        persist_cfg,
        ["state-inference"],
        use_cache=False,
        persist_run=True,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter([("TargetA", loaded, AnalysisGraphStub())])
        ),
        get_enabled_analyzers_fn=lambda: [SimpleNamespace(key="state-inference", name="State inference", run=_explode)],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.run_id is not None
    stored = load_run(result.run_id, runs_dir=tmp_path / "runs")
    assert stored is not None
    analyzer = stored.targets[0].analyzers[0]
    assert analyzer.status == "failed"
    assert analyzer.summary == "State inference failed: RuntimeError"
    assert "boom" not in (analyzer.summary or "")
    assert [(failure.analyzer_name, failure.target_name) for failure in result.analyzer_failures] == [
        ("State inference", "TargetA")
    ]


def test_pseudo_target_is_not_persisted_in_the_run_record() -> None:
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(lambda *_args, **_kwargs: iter(())),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                scope="per-run",
                run=lambda _context: SimpleNamespace(summary=lambda: "ok", issues=[]),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    record = checks_application.build_run_record(result, ConfigDict(**deepcopy(DEFAULT_CONFIG)))

    assert [(target.target_name, target.is_library) for target in record.targets] == []


def test_analyzer_issue_count_matches_the_findings_it_stores():
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    analyzer = result.targets[0].analyzers[0]
    assert analyzer.findings == ()
    assert analyzer.issue_count == 0


def test_debug_run_keeps_the_full_analyzer_failure_text() -> None:
    def _explode(_context: AnalysisContext):
        raise RuntimeError("boom")

    debug_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    debug_cfg["debug"] = True

    result = checks_application.collect_run_checks_result(
        debug_cfg,
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", SimpleNamespace(header=SimpleNamespace(name="TargetA")), AnalysisGraphStub())]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [SimpleNamespace(key="state-inference", name="State inference", run=_explode)],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert result.targets[0].analyzers[0].summary == "State inference failed: boom"


def test_run_record_keeps_the_target_load_duration() -> None:
    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    record = checks_application.build_run_record(result, ConfigDict(**deepcopy(DEFAULT_CONFIG)))

    load_duration_ms = record.targets[0].load_duration_ms
    assert load_duration_ms is not None
    assert load_duration_ms >= 0.0


def _two_target_analyzers(calls: list[tuple[str, str]]) -> Callable[[], list[SimpleNamespace]]:
    def make(key: str) -> SimpleNamespace:
        def run(context: AnalysisContext) -> SimpleNamespace:
            target = context.base_picture.header.name
            calls.append((target, key))
            return SimpleNamespace(
                issues=[Issue(kind=f"{key}-finding", message=f"{key} on {target}", module_path=[target])],
                summary=lambda: f"{key} summary",
            )

        return SimpleNamespace(key=key, name=key.title(), run=run)

    return lambda: [make(key) for key in ("first", "second")]


def test_a_two_target_run_runs_each_analyzer_in_order_in_the_parent() -> None:
    calls: list[tuple[str, str]] = []

    def _projects(*_args: object, **_kwargs: object) -> Iterator[LoadedProjectParts]:
        yield ("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))
        yield ("TargetB", named_object("TargetB"), AnalysisGraphStub(unavailable_libraries=set()))

    two_target_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    two_target_cfg["analyzed_programs_and_libraries"] = ["TargetA", "TargetB"]

    result = checks_application.collect_run_checks_result(
        two_target_cfg,
        ["first", "second"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(_projects),
        get_enabled_analyzers_fn=_two_target_analyzers(calls),
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert calls == [
        ("TargetA", "first"),
        ("TargetA", "second"),
        ("TargetB", "first"),
        ("TargetB", "second"),
    ]
    assert [
        (
            target.target_name,
            [
                (analyzer.key, [(finding.kind, finding.message) for finding in analyzer.findings])
                for analyzer in target.analyzers
            ],
        )
        for target in result.targets
    ] == [
        (
            "TargetA",
            [
                ("first", [("first-finding", "first on TargetA")]),
                ("second", [("second-finding", "second on TargetA")]),
            ],
        ),
        (
            "TargetB",
            [
                ("first", [("first-finding", "first on TargetB")]),
                ("second", [("second-finding", "second on TargetB")]),
            ],
        ),
    ]


def test_the_variables_and_datatype_fields_group_runs_adjacent_in_the_parent() -> None:
    calls: list[str] = []

    def make(key: str) -> SimpleNamespace:
        def run(_context: object) -> SimpleNamespace:
            calls.append(key)
            return SimpleNamespace(issues=[], summary=lambda: f"{key} summary")

        return SimpleNamespace(key=key, name=key.title(), run=run)

    result = checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["variables", "sfc", "datatype-fields"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))]
            ),
        ),
        get_enabled_analyzers_fn=lambda: [make(key) for key in ("variables", "sfc", "datatype-fields")],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
    )

    assert calls == ["variables", "datatype-fields", "sfc"]
    assert [analyzer.key for analyzer in result.targets[0].analyzers] == ["variables", "datatype-fields", "sfc"]


def test_collect_run_checks_result_reports_target_and_analyzer_progress() -> None:
    events: list[AnalysisProgressEvent] = []

    def _projects(*_args: object, **_kwargs: object) -> Iterator[LoadedProjectParts]:
        yield ("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))
        yield ("TargetB", named_object("TargetB"), AnalysisGraphStub(unavailable_libraries=set()))

    two_target_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    two_target_cfg["analyzed_programs_and_libraries"] = ["TargetA", "TargetB"]

    checks_application.collect_run_checks_result(
        two_target_cfg,
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(_projects),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        progress=events.append,
    )

    assert [event.phase for event in events] == [
        ProgressPhase.START,
        ProgressPhase.ANALYZING,
        ProgressPhase.TARGET_COMPLETE,
        ProgressPhase.ANALYZING,
        ProgressPhase.TARGET_COMPLETE,
    ]
    assert events[0].target_total == 2
    assert events[0].analyzer_total == 1
    assert (events[1].target_name, events[1].analyzer_index, events[1].analyzer_total) == ("TargetA", 1, 1)
    assert (events[2].target_index, events[2].target_name) == (1, "TargetA")
    assert (events[4].target_index, events[4].target_name) == (2, "TargetB")


def test_collect_run_checks_result_reports_project_wide_progress() -> None:
    events: list[AnalysisProgressEvent] = []

    checks_application.collect_run_checks_result(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        ["duplicate-code"],
        iter_loaded_projects_fn=_loaded_projects(lambda *_args, **_kwargs: iter(())),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="duplicate-code",
                name="Duplicate code",
                scope="per-run",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        progress=events.append,
    )

    assert [event.phase for event in events] == [ProgressPhase.START, ProgressPhase.ANALYZING]
    assert events[0].target_total == 0
    assert events[0].project_wide_total == 1
    assert events[1].project_wide is True
    assert (events[1].analyzer_index, events[1].analyzer_total) == (1, 0)
    assert events[1].analyzer_name == "Duplicate code"


def test_collect_run_checks_result_reports_mixed_scope_start_counts() -> None:
    events: list[AnalysisProgressEvent] = []

    def _projects(*_args: object, **_kwargs: object) -> Iterator[LoadedProjectParts]:
        yield ("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))

    mixed_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    mixed_cfg["analyzed_programs_and_libraries"] = ["TargetA"]

    checks_application.collect_run_checks_result(
        mixed_cfg,
        ["state-inference", "duplicate-code"],
        iter_loaded_projects_fn=_loaded_projects(_projects),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            ),
            SimpleNamespace(
                key="duplicate-code",
                name="Duplicate code",
                scope="per-run",
                run=lambda _context: SimpleNamespace(issues=[], summary=lambda: "summary"),
            ),
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        self_check_fn=lambda _cfg: True,
        progress=events.append,
    )

    start = events[0]
    assert start.phase is ProgressPhase.START
    assert (start.target_total, start.analyzer_total, start.project_wide_total) == (1, 1, 1)
    assert (
        analysis_start_message(start.target_total, start.analyzer_total, start.project_wide_total)
        == "Running 2 selected analyzers across 1 target: 1 per target, 1 configuration-wide."
    )


def test_self_check_preflight_receives_the_selected_analyzers() -> None:
    seen: dict[str, object] = {}

    def _check(cfg: Mapping[str, object]) -> bool:
        seen.update(dict(cfg))
        return True

    ok, lines = checks_application._run_self_check_preflight(
        ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        self_check_fn=_check,
        selected_analyzers=("icf",),
    )

    assert ok is True
    assert lines == []
    assert seen["analyzers"] == ["icf"]
