# pyright: reportUnknownLambdaType=false, reportPrivateUsage=false
"""Tests for the in-process analyzer execution helpers."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import NoReturn

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.analyzers import registry as analysis_dispatch_module
from sattlint.analyzers.framework import AnalysisContext, Analyzer, AnalyzerSpec, Issue
from sattlint.application import analyzer_workers
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.timings import PhaseTiming
from sattlint.models.project_graph import ProjectGraph


class ReportDouble:
    """A minimal analyzer report: a summary, issues, and optional phase timings."""

    def __init__(
        self,
        *,
        summary: str = "summary",
        issues: list[Issue] | None = None,
        phase_timings: list[PhaseTiming] | None = None,
    ) -> None:
        self.name = "Report"
        self.issues = [] if issues is None else issues
        self._summary = summary
        self.phase_timings = phase_timings

    def summary(self) -> str:
        return self._summary


def make_run(
    *,
    target_name: str = "TargetA",
    specs: dict[str, AnalyzerSpec] | None = None,
) -> analyzer_workers.AnalyzerRun:
    context = AnalysisContext(
        base_picture=BasePicture(header=ModuleHeader(name=target_name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)))
    )
    return analyzer_workers.AnalyzerRun(
        cfg=ConfigDict(**deepcopy(DEFAULT_CONFIG)),
        target_name=target_name,
        context=context,
        graph=ProjectGraph(),
        report_cache=None,
        report_cache_key=lambda _project, _analyzer: "cache-key",
        specs={} if specs is None else specs,
    )


def make_spec(
    key: str,
    run: Analyzer,
    *,
    name: str | None = None,
) -> AnalyzerSpec:
    return AnalyzerSpec(
        key=key,
        name=name or key.title(),
        description="",
        run=run,
    )


def test_analyze_job_normalizes_the_report_into_a_result_record() -> None:
    phase_timings = [PhaseTiming(phase="walk", duration_ms=12.5)]
    report = ReportDouble(
        summary="one issue",
        issues=[Issue(kind="unused", message="never read")],
        phase_timings=phase_timings,
    )
    run = make_run(specs={"first": make_spec("first", lambda context: report, name="First")})

    job = analyzer_workers.analyze_job(run, "first")

    assert job.key == "first"
    assert job.phase_timings_ms[0].phase == "walk"
    assert job.result.key == "first"
    assert job.result.name == "First"
    assert job.result.status == "completed"
    assert job.result.summary == "one issue"
    assert job.result.report_kind == "ReportDouble"
    assert job.result.issue_count == 1
    assert job.result.duration_ms is not None
    assert job.result.findings[0].kind == "unused"
    assert job.result.findings[0].module_path == ("TargetA",)


def test_analyze_job_runs_the_report_cache_and_passes_its_report_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_cache(graph: object, *, run_fn: Callable[[], object], **kwargs: object) -> object:
        analyzer_cache_key = kwargs["analyzer_cache_key"]
        assert isinstance(analyzer_cache_key, str)
        cache_provenance = getattr(graph, "cache_provenance", None)
        calls.append((str(getattr(cache_provenance, "analysis_cache_key", None)), analyzer_cache_key))
        return run_fn()

    monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_cache)
    run = make_run(specs={"first": make_spec("first", lambda context: ReportDouble(summary="cached"))})

    job = analyzer_workers.analyze_job(run, "first")

    assert calls == [("None", "first")]
    assert job.result.summary == "cached"


def test_analyze_job_lets_the_analyzer_failure_escape() -> None:
    def explode(context: AnalysisContext) -> NoReturn:
        del context
        raise RuntimeError("internal detail")

    run = make_run(specs={"first": make_spec("first", explode)})

    with pytest.raises(RuntimeError, match="internal detail"):
        analyzer_workers.analyze_job(run, "first")


def test_degraded_job_result_hides_the_exception_text_by_default() -> None:
    run = make_run(specs={"first": make_spec("first", lambda context: ReportDouble(), name="First")})

    job = analyzer_workers.degraded_job_result(run, "first", RuntimeError("secret path"))

    assert job.key == "first"
    assert job.result.status == "failed"
    assert job.result.issue_count == 0
    assert job.result.summary == "First failed: RuntimeError"


def test_degraded_job_result_keeps_detail_in_debug_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(specs={"first": make_spec("first", lambda context: ReportDouble(), name="First")})
    debug_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    debug_cfg["debug"] = True
    run = analyzer_workers.AnalyzerRun(
        cfg=debug_cfg,
        target_name=run.target_name,
        context=run.context,
        graph=run.graph,
        report_cache=None,
        report_cache_key=run.report_cache_key,
        specs=run.specs,
    )

    job = analyzer_workers.degraded_job_result(run, "first", RuntimeError("secret path"))

    assert job.result.summary == "First failed: secret path"


def test_dispatch_is_the_only_analyzer_entry_point() -> None:
    """The analyzer loop runs through the same registry dispatch as the CLI."""
    calls: list[str] = []
    report = ReportDouble(summary="dispatched")
    run = make_run(specs={"first": make_spec("first", lambda context: report)})

    original = analysis_dispatch_module.run_registry_analyzer
    try:
        analysis_dispatch_module.run_registry_analyzer = lambda spec, context: (
            calls.append(spec.key) or report  # type: ignore[func-returns-value]
        )
        analyzer_workers.analyze_job(run, "first")
    finally:
        analysis_dispatch_module.run_registry_analyzer = original

    assert calls == ["first"]


def test_analyzers_that_share_work_form_one_job() -> None:
    """`variables` publishes the views `datatype-fields` consumes."""
    jobs = analyzer_workers.analyzer_jobs(("sfc", "variables", "datatype-fields"))

    assert jobs == (("sfc",), ("variables", "datatype-fields"))


def test_a_group_keeps_only_the_selected_members() -> None:
    assert analyzer_workers.analyzer_jobs(("datatype-fields",)) == (("datatype-fields",),)
    assert analyzer_workers.analyzer_jobs(("variables", "sfc")) == (("variables",), ("sfc",))


def test_unrelated_analyzers_stay_one_job_each() -> None:
    jobs = analyzer_workers.analyzer_jobs(("sfc", "same-cycle", "dataflow"))

    assert jobs == (("sfc",), ("same-cycle",), ("dataflow",))


def test_same_cycle_is_grouped_after_variables_for_shared_artifacts() -> None:
    jobs = analyzer_workers.analyzer_jobs(("sfc", "same-cycle", "variables"))

    assert jobs == (("sfc",), ("variables", "same-cycle"))
    assert analyzer_workers.analyzer_jobs(("variables", "datatype-fields", "same-cycle")) == (
        ("variables", "datatype-fields", "same-cycle"),
    )


def test_publishes_shared_artifacts_for_selected_consumers_variables_alone() -> None:
    """When variables runs alone, no consumer is selected, so the cache applies."""
    run = make_run(specs={"variables": make_spec("variables", lambda context: ReportDouble())})

    assert analyzer_workers._publishes_shared_artifacts_for_selected_consumers(run, "variables") is False


def test_publishes_shared_artifacts_for_selected_consumers_variables_with_datatype_fields() -> None:
    """When datatype-fields is selected, variables must run to publish shared artifacts."""
    run = make_run(
        specs={
            "variables": make_spec("variables", lambda context: ReportDouble()),
            "datatype-fields": make_spec("datatype-fields", lambda context: ReportDouble()),
        }
    )

    assert analyzer_workers._publishes_shared_artifacts_for_selected_consumers(run, "variables") is True


def test_publishes_shared_artifacts_for_selected_consumers_variables_with_same_cycle() -> None:
    """When same-cycle is selected, variables must run to publish shared artifacts."""
    run = make_run(
        specs={
            "variables": make_spec("variables", lambda context: ReportDouble()),
            "same-cycle": make_spec("same-cycle", lambda context: ReportDouble()),
        }
    )

    assert analyzer_workers._publishes_shared_artifacts_for_selected_consumers(run, "variables") is True


def test_publishes_shared_artifacts_for_selected_consumers_datatype_fields_is_not_a_producer() -> None:
    """datatype-fields is a consumer, not a producer; the cache decision does not apply to it."""
    run = make_run(
        specs={
            "variables": make_spec("variables", lambda context: ReportDouble()),
            "datatype-fields": make_spec("datatype-fields", lambda context: ReportDouble()),
        }
    )

    assert analyzer_workers._publishes_shared_artifacts_for_selected_consumers(run, "datatype-fields") is False


def test_publishes_shared_artifacts_for_selected_consumers_unrelated_analyzer() -> None:
    """Analyzers outside SEQUENTIAL_GROUPS are never affected."""
    run = make_run(
        specs={
            "variables": make_spec("variables", lambda context: ReportDouble()),
            "datatype-fields": make_spec("datatype-fields", lambda context: ReportDouble()),
            "sfc": make_spec("sfc", lambda context: ReportDouble()),
        }
    )

    assert analyzer_workers._publishes_shared_artifacts_for_selected_consumers(run, "sfc") is False
