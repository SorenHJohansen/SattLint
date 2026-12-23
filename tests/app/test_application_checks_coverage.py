# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Behaviour of the checks facade and its execution helpers.

These tests cover the seams the full pipeline reaches only on a single branch:
a rejected analyzer scope, a warm-cache shortcut that cannot be proven, a
cancelled target, and the completeness record stored beside a target's reports.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from copy import deepcopy
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import ModuleHeader

from sattlint.analyzers.framework import AnalysisContext, AnalyzerSpec
from sattlint.application import analyzer_workers, checks_execution
from sattlint.application import checks as checks_application
from sattlint.application.checks_execution import (
    AnalyzerExecution,
    CachedTargetProbe,
    TargetExecution,
    TargetRunOutcome,
    _TargetPresentation,
)
from sattlint.application.checks_results import ChecksAnalyzerResult, ChecksTargetResult, ReportDetail
from sattlint.application.findings import FindingSourceIndex, build_source_index
from sattlint.application.project import LoadedProject
from sattlint.cache import AnalysisReportCache
from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core import profiling as profiling_module
from sattlint.core.timings import NamedTimings, PhaseTiming, TimingBottleneck
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture
from sattlint.runs import RunModuleRecord
from tests.helpers import AnalysisGraphStub, named_object

LoadedProjectParts = tuple[str, object, object]


def _picture(name: str) -> BasePicture:
    """A real, empty base picture for the target seams."""
    return BasePicture(header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)), name="")


def _cfg(**overrides: object) -> ConfigDict:
    return cast(ConfigDict, {**deepcopy(DEFAULT_CONFIG), **overrides})


def _spec(key: str, name: str | None = None, *, scope: str = "per-target") -> SimpleNamespace:
    return SimpleNamespace(key=key, name=name or key.title(), scope=scope)


def _loaded_projects(
    source: Callable[..., Iterable[LoadedProjectParts]],
) -> Callable[..., Iterator[LoadedProject]]:
    """Adapt a duck-typed target double to the loader callback seam."""
    return cast(Callable[..., Iterator[LoadedProject]], source)


def _cache_key(project_key: str, analyzer_key: str) -> str:
    return f"{project_key}:{analyzer_key}"


def _project_key(_cfg: ConfigDict, target_name: str) -> str:
    del target_name
    return "project"


def _empty_source_index() -> FindingSourceIndex:
    return build_source_index(unit_file=None, source_files=())


def _execution(*, emit: Callable[[str], None] | None = None) -> TargetExecution:
    return TargetExecution(
        cfg=_cfg(),
        analyzers=(),
        per_target_analyzers=(),
        report_cache=None,
        report_cache_key=_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=lambda _cfg, _bp, _graph: False,
        emit_line=emit if emit is not None else (lambda _line: None),
    )


class _ReportCacheStub:
    """A report cache that returns a fixed payload per key."""

    def __init__(self, payloads: Mapping[str, object]) -> None:
        self.payloads = dict(payloads)
        self.cleared: list[str] = []

    def load(self, key: str) -> object | None:
        return self.payloads.get(key)

    def load_many_if_current(self, keys: list[str]) -> dict[str, object] | None:
        loaded: dict[str, object] = {}
        for key in keys:
            payload = self.load(key)
            if payload is None:
                return None
            loaded[key] = payload
        return loaded

    def clear(self, key: str) -> None:
        self.cleared.append(key)


class _ValidatingCache:
    """Inner cache that records the validation requests the adapter forwards."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, bool]] = []

    def load(self, key: str) -> object | None:
        del key
        return None

    def validate(self, payload: object, *, fast: bool = False) -> bool:
        self.calls.append((payload, fast))
        return fast


# --- partition and source scanning -----------------------------------------


def test_partition_analyzers_rejects_an_unknown_scope() -> None:
    analyzers = cast(list[AnalyzerSpec], [_spec("alpha", scope="project-wide")])

    with pytest.raises(ValueError, match="Analyzer 'alpha' declares an unsupported scope 'project-wide'"):
        checks_execution.partition_analyzers(analyzers)


def test_configured_source_files_treats_an_unreadable_root_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(_cfg: object, *, session: object = None) -> object:
        del session
        raise OSError("permission denied")

    monkeypatch.setattr(checks_execution, "collect_inventory_files", unreadable)

    assert checks_execution._configured_source_files(_cfg()) == ({}, ())


# --- analyzer execution ----------------------------------------------------


def test_analyzer_phase_bottleneck_ignores_empty_and_slower_candidates() -> None:
    bottleneck = checks_execution._analyzer_phase_bottleneck(
        {
            "empty": (),
            "slower": (PhaseTiming(phase="collect", duration_ms=2.0),),
            "faster": (PhaseTiming(phase="report", duration_ms=1.0),),
        }
    )

    assert bottleneck == TimingBottleneck(kind="analyzer-phase", name="collect", duration_ms=2.0, analyzer_key="slower")
    assert checks_execution._analyzer_phase_bottleneck({}) is None


def test_an_analyzer_without_a_duration_or_summary_keeps_the_measured_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitted: list[str] = []
    timings: dict[str, float] = {}
    phase_timings: dict[str, tuple[PhaseTiming, ...]] = {}
    result = ChecksAnalyzerResult(key="alpha", name="Alpha", status="completed")
    job = analyzer_workers.AnalyzerJobResult(key="alpha", result=result)
    monkeypatch.setattr(
        checks_execution.output_module,
        "run_with_live_status",
        lambda _status, run_fn: run_fn(),
    )

    run = analyzer_workers.AnalyzerRun(
        cfg=_cfg(),
        target_name="TargetA",
        context=AnalysisContext(base_picture=_picture("TargetA")),
        graph=ProjectGraph(),
        report_cache=None,
        report_cache_key=_cache_key,
        specs={},
    )

    outcome = checks_execution._run_target_analyzer(
        run,
        cast(AnalyzerSpec, _spec("alpha", "Alpha")),
        _execution(emit=emitted.append),
        timings,
        phase_timings,
        analyzer_index=1,
        analyzer_total=1,
        source_index=_empty_source_index(),
        compute_fn=lambda: job,
    )

    assert outcome == AnalyzerExecution(result=result)
    assert timings == {}
    assert phase_timings == {}
    assert emitted == ["\n=== Alpha (alpha) ==="]


def test_target_profiler_payload_reports_a_phase_bottleneck_without_an_analyzer_one() -> None:
    phase_bottleneck = TimingBottleneck(
        kind="analyzer-phase",
        name="report",
        duration_ms=2.0,
        analyzer_key="alpha",
    )

    payload = checks_execution._target_profiler_payload(
        _execution(),
        {},
        {},
        NamedTimings.of({}),
        NamedTimings.of({}),
        None,
        phase_bottleneck,
    )

    assert "analyzer_bottleneck" not in payload
    assert payload["analyzer_phase_bottleneck"] == phase_bottleneck.to_dict()
    assert payload["bottleneck_kind"] == "analyzer-phase"
    assert payload["bottleneck"] == phase_bottleneck.to_dict()
    assert payload["analyzer_timings_ms"] == {}


# --- presentation cache ----------------------------------------------------


def test_presented_cache_validates_through_the_inner_cache() -> None:
    inner = _ValidatingCache()
    adapter = checks_execution._PresentedReportCache(
        cast(AnalysisReportCache, inner),
        _picture("TargetA"),
    )

    assert adapter.validate({"report": 1}, fast=True) is True
    assert inner.calls == [({"report": 1}, True)]


def test_load_target_presentation_requires_a_stored_presentation() -> None:
    module = RunModuleRecord(name="Root")

    assert checks_execution._load_target_presentation({"report": object()}) is None
    assert checks_execution._load_target_presentation({"report": _TargetPresentation(module=module)}) is module


def test_a_finding_without_a_module_path_is_not_rewritten() -> None:
    report = SimpleNamespace(issues=[SimpleNamespace(module_path=None)], hits=())

    assert checks_execution._report_needs_instance_path_rewrite(report) is False


def test_a_finding_with_a_plain_module_path_is_not_rewritten() -> None:
    report = SimpleNamespace(issues=[SimpleNamespace(module_path=["Root", "Worker"])], hits=())

    assert checks_execution._report_needs_instance_path_rewrite(report) is False


def test_probe_module_tree_rejects_empty_payloads_and_reads_a_presentation() -> None:
    module = RunModuleRecord(name="Root")

    assert checks_execution._probe_module_tree(None) is None
    assert checks_execution._probe_module_tree({"other": 1}) is None
    assert checks_execution._probe_module_tree({"report": _TargetPresentation(module=module)}) is module


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (object(), None),
        (SimpleNamespace(summary=5), None),
        (SimpleNamespace(summary=lambda: "done"), "done"),
    ],
)
def test_summary_text_reads_only_a_callable_summary(report: object, expected: str | None) -> None:
    assert checks_execution._summary_text(report) == expected


# --- warm-cache probes -----------------------------------------------------


def _probe_target(
    *,
    payloads: Mapping[str, object],
    specs: list[SimpleNamespace] | None = None,
    report_detail: ReportDetail = "full",
) -> ChecksTargetResult | None:
    return checks_execution._probe_target(
        _cfg(),
        "TargetA",
        specs=cast("list[AnalyzerSpec]", specs if specs is not None else [_spec("variables")]),
        target_names=["TargetA"],
        report_cache=cast(AnalysisReportCache, _ReportCacheStub(payloads)),
        report_cache_key=_cache_key,
        project_cache_key_fn=_project_key,
        source_index=_empty_source_index(),
        report_detail=report_detail,
    )


def test_probe_target_declines_when_the_load_preflight_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*_args: object, **_kwargs: object) -> None:
        raise ValueError("too many configured targets")

    monkeypatch.setattr(checks_execution.project_loading_module, "validate_target_inputs", reject)

    assert _probe_target(payloads={}) is None


def test_probe_target_declines_a_report_without_a_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "validate_target_inputs",
        lambda *_args, **_kwargs: None,
    )
    report = SimpleNamespace(issues=[], hits=[])

    assert _probe_target(payloads={"project:variables": {"report": report}}) is None


def test_probe_target_declines_a_concise_report_without_a_callable_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "validate_target_inputs",
        lambda *_args, **_kwargs: None,
    )
    report = SimpleNamespace(issues=[], hits=[], summary=5)

    assert (
        _probe_target(
            payloads={"project:variables": {"report": report}},
            report_detail="summary",
        )
        is None
    )


def test_probe_target_accepts_a_concise_report_with_a_callable_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "validate_target_inputs",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "target_is_library_by_name",
        lambda *_args, **_kwargs: False,
    )
    report = SimpleNamespace(issues=[], hits=[], summary=lambda: "variables summary")

    result = _probe_target(
        payloads={"project:variables": {"report": report}},
        report_detail="summary",
    )

    assert result is not None
    assert result.analyzers[0].summary is None


def test_probe_target_declines_when_library_classification_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "validate_target_inputs",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        checks_execution.project_loading_module,
        "target_is_library_by_name",
        lambda *_args, **_kwargs: None,
    )
    report = SimpleNamespace(issues=[], hits=[], summary=lambda: "variables summary")

    assert _probe_target(payloads={"project:variables": {"report": report}}) is None


# --- target outcome sequencing --------------------------------------------


def _cached_probe(target_name: str) -> CachedTargetProbe:
    return CachedTargetProbe(
        result=ChecksTargetResult(
            target_name=target_name,
            is_library=False,
            analyzers=(ChecksAnalyzerResult(key="alpha", name="Alpha", status="completed", summary="ok"),),
        ),
        load_duration_ms=0.5,
    )


def test_a_loader_that_repeats_a_cached_target_does_not_duplicate_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[str] = []

    def fake_execute(target_name: str, *_args: object, **_kwargs: object) -> TargetRunOutcome:
        executed.append(target_name)
        return TargetRunOutcome(
            target=ChecksTargetResult(target_name=target_name, is_library=False, analyzers=()),
        )

    monkeypatch.setattr(checks_execution, "execute_target", fake_execute)
    cached = {"TargetA": _cached_probe("TargetA"), "TargetB": _cached_probe("TargetB")}
    loaded = iter(
        [
            ("TargetB", _picture("TargetB"), ProjectGraph()),
            ("TargetA", _picture("TargetA"), ProjectGraph()),
        ]
    )

    outcomes = list(
        checks_execution.iter_target_outcomes(
            ["TargetA", "TargetB"],
            loaded,
            execution=_execution(),
            cached=cached,
        )
    )

    assert [(outcome.target.target_name, outcome.cancelled) for outcome in outcomes] == [
        ("TargetA", False),
        ("TargetB", False),
        ("TargetA", False),
    ]
    assert executed == ["TargetA"]


def test_a_cancelled_target_stops_the_remaining_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[str] = []

    def fake_execute(target_name: str, *_args: object, **_kwargs: object) -> TargetRunOutcome:
        executed.append(target_name)
        return TargetRunOutcome(
            target=ChecksTargetResult(target_name=target_name, is_library=False, analyzers=()),
            cancelled=True,
        )

    monkeypatch.setattr(checks_execution, "execute_target", fake_execute)
    loaded = iter(
        [
            ("TargetA", _picture("TargetA"), ProjectGraph()),
            ("TargetB", _picture("TargetB"), ProjectGraph()),
        ]
    )

    outcomes = list(
        checks_execution.iter_target_outcomes(
            ["TargetA", "TargetB"],
            loaded,
            execution=_execution(),
            cached={},
        )
    )

    assert [(outcome.target.target_name, outcome.cancelled) for outcome in outcomes] == [("TargetA", True)]
    assert executed == ["TargetA"]


def test_emitting_a_cached_target_skips_an_analyzer_without_a_summary() -> None:
    emitted: list[str] = []
    probe = CachedTargetProbe(
        result=ChecksTargetResult(
            target_name="TargetA",
            is_library=False,
            analyzers=(
                ChecksAnalyzerResult(key="alpha", name="Alpha", status="completed", summary=None),
                ChecksAnalyzerResult(key="beta", name="Beta", status="completed", summary="beta summary"),
            ),
        ),
        load_duration_ms=1.25,
    )

    result = checks_execution._emit_cached_target(probe, _execution(emit=emitted.append))

    assert emitted == ["\n=== Target: TargetA ===", "\n=== Alpha (alpha) ===", "\n=== Beta (beta) ===", "beta summary"]
    assert result.load_duration_ms == 1.25


# --- shared artifact profile ----------------------------------------------


def test_profile_analyzers_emits_the_shared_artifact_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATTLINT_PROFILE_ANALYZERS", "1")

    result = checks_application.collect_run_checks_result(
        _cfg(),
        ["state-inference"],
        use_cache=False,
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [("TargetA", named_object("TargetA"), AnalysisGraphStub(unavailable_libraries=set()))]
            )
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

    profile = result.targets[0].shared_artifact_profile
    assert profile is not None
    assert profile.startswith("Analyzer reuse profile for TargetA: shared-artifact-holders=")
    assert "variable-foundation-builds=" in profile
    assert profile in result.output_lines


# --- checks facade helpers -------------------------------------------------


def test_self_check_preflight_passes_when_no_checker_is_configured() -> None:
    assert checks_application._run_self_check_preflight(_cfg(), self_check_fn=None) == (True, [])


def test_self_check_failure_prints_every_reported_line() -> None:
    emitted: list[str] = []

    checks_application._emit_self_check_failure(["required directory is missing"], emitted.append)

    assert emitted == [
        "required directory is missing",
        "❌ Self-check failed. Analysis aborted before the checks pipeline started.",
        "Fix the reported issues and rerun.",
    ]


def test_a_completeness_record_without_graph_metadata_is_not_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[tuple[object, object]] = []

    class RecordingCache:
        def save(self, key: str, *, report: object, files: object, presented: bool) -> bool:
            saved.append((key, report))
            del files, presented
            return True

    monkeypatch.setattr(
        checks_application.report_cache_module,
        "graph_analysis_cache_metadata",
        lambda _graph: None,
    )

    checks_application._save_completeness_record(
        cast(AnalysisReportCache, RecordingCache()),
        report_cache_key=_cache_key,
        graph=ProjectGraph(),
        record=checks_application._TargetCompletenessRecord(
            suppressed_diagnostics={"unresolved": 1},
            unavailable_libraries=(),
        ),
    )

    assert saved == []


def test_a_completeness_record_is_absent_without_a_report_cache() -> None:
    assert (
        checks_application._load_completeness_record(
            None,
            report_cache_key=_cache_key,
            project_key="project",
        )
        is None
    )


def test_per_run_results_are_yielded_without_a_profiler_or_a_summary() -> None:
    emitted: list[str] = []
    spec = _spec("icf", "ICF configuration", scope="per-run")
    spec.run = lambda _context: SimpleNamespace(issues=[], summary=lambda: "")

    results = list(
        checks_application._iter_per_run_analyzer_results(
            cast("list[AnalyzerSpec]", [spec]),
            _cfg(),
            emitted.append,
        )
    )

    assert [result.is_pseudo for result in results] == [True]
    assert [result.analyzers[0].summary for result in results] == [""]
    assert emitted == ["\n=== ICF configuration (icf) ==="]
