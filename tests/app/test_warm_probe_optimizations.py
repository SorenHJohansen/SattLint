# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Cheap warm-probe failure, presented-hit reuse, and metadata write avoidance."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint import cache as cache_module
from sattlint.analyzers.framework import AnalysisContext, AnalyzerSpec
from sattlint.application import analyzer_workers, checks_execution
from sattlint.application import checks as checks_application
from sattlint.application.checks_execution import TargetExecution, _TargetPresentation
from sattlint.application.checks_results import ChecksRunResult
from sattlint.application.findings import FindingSourceIndex
from sattlint.cache import AnalysisReportCache
from sattlint.cache import classes as cache_classes
from sattlint.cli import commands as commands_module
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core import profiling as profiling_module
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.runs import RunModuleRecord, RunRecord


def _cfg() -> ConfigDict:
    return cast(ConfigDict, deepcopy(DEFAULT_CONFIG))


def _spec(key: str = "variables") -> SimpleNamespace:
    return SimpleNamespace(key=key, name=key.title(), scope="per-target")


def _cache_key(project_key: str, analyzer_key: str) -> str:
    return f"{project_key}.{analyzer_key}"


def _project_key(_cfg: ConfigDict, _target_name: str) -> str:
    return "project"


def _empty_source_index() -> FindingSourceIndex:
    return FindingSourceIndex()


class _RecordingBatchCache:
    def __init__(self, payloads: Mapping[str, object]) -> None:
        self.payloads = dict(payloads)
        self.batch_keys: list[list[str]] = []
        self.load_keys: list[str] = []
        self.cleared: list[str] = []

    def load_many_if_current(self, keys: list[str]) -> dict[str, object] | None:
        self.batch_keys.append(list(keys))
        if any(key not in self.payloads for key in keys):
            return None
        return {key: self.payloads[key] for key in keys}

    def load(self, key: str) -> object | None:
        self.load_keys.append(key)
        return self.payloads.get(key)

    def clear(self, key: str) -> None:
        self.cleared.append(key)


def _report() -> SimpleNamespace:
    return SimpleNamespace(issues=[], hits=[], summary=lambda: "summary")


def _probe(
    *,
    cache: _RecordingBatchCache,
    specs: list[SimpleNamespace],
    build_module_tree: bool = False,
    report_detail: str = "full",
) -> object:
    return checks_execution._probe_target(
        _cfg(),
        "TargetA",
        specs=cast("list[AnalyzerSpec]", specs),
        target_names=["TargetA"],
        report_cache=cast(AnalysisReportCache, cache),
        report_cache_key=_cache_key,
        project_cache_key_fn=_project_key,
        source_index=_empty_source_index(),
        build_module_tree=build_module_tree,
        report_detail=cast("checks_execution.ReportDetail", report_detail),
    )


def test_probe_declines_an_unknown_classification_before_touching_the_cache(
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
    cache = _RecordingBatchCache({"project.variables": {"report": _report()}})

    assert _probe(cache=cache, specs=[_spec()]) is None
    assert cache.batch_keys == []
    assert cache.load_keys == []


def test_probe_batches_report_and_presentation_availability_without_individual_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = RunModuleRecord(name="Root")
    cache = _RecordingBatchCache(
        {
            "project.variables": {"report": _report()},
            "project.@target-presentation": {"report": _TargetPresentation(module=module)},
        }
    )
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

    result = cast(
        checks_execution.ChecksTargetResult | None,
        _probe(cache=cache, specs=[_spec()], build_module_tree=True),
    )

    assert result is not None
    assert result.module is module
    assert cache.batch_keys == [["project.variables", "project.@target-presentation"]]
    assert cache.load_keys == []


def _stub_probe_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_probe_declines_when_the_presentation_entry_has_no_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probe_preflight(monkeypatch)
    cache = _RecordingBatchCache(
        {
            "project.variables": {"report": _report()},
            "project.@target-presentation": {"report": object()},
        }
    )

    assert _probe(cache=cache, specs=[_spec()], build_module_tree=True) is None


def test_probe_declines_when_a_batched_payload_lacks_its_report(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probe_preflight(monkeypatch)
    cache = _RecordingBatchCache({"project.variables": {"presented": True}})

    assert _probe(cache=cache, specs=[_spec()]) is None


def test_probe_declines_a_full_report_without_a_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_probe_preflight(monkeypatch)
    cache = _RecordingBatchCache({"project.variables": {"report": SimpleNamespace(issues=[], hits=[])}})

    assert _probe(cache=cache, specs=[_spec()]) is None


def test_probe_declines_a_concise_report_without_a_callable_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_probe_preflight(monkeypatch)
    cache = _RecordingBatchCache({"project.variables": {"report": SimpleNamespace(issues=[], hits=[], summary=5)}})

    assert _probe(cache=cache, specs=[_spec()], report_detail="summary") is None


def test_a_presented_report_does_not_scan_its_issue_paths_for_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _RecordingBatchCache({"project.variables": {"report": _report(), "presented": True}})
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
    monkeypatch.setattr(
        checks_execution,
        "_report_needs_instance_path_rewrite",
        lambda _report: (_ for _ in ()).throw(AssertionError("a presented report needs no rewrite scan")),
    )

    result = cast(
        checks_execution.ChecksTargetResult | None,
        _probe(cache=cache, specs=[_spec()]),
    )

    assert result is not None
    assert result.analyzers[0].summary == "summary"


def test_analyze_job_skips_typedef_rewrite_for_a_presented_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rewrites: list[object] = []
    report = _report()

    def fake_cache(_graph: object, **kwargs: object) -> object:
        on_hit = kwargs["on_cache_hit"]
        assert callable(on_hit)
        on_hit(True)
        return report

    monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_cache)
    monkeypatch.setattr(
        analyzer_workers,
        "_rewrite_typedef_issue_paths",
        lambda target, _base: rewrites.append(target),
    )
    context = AnalysisContext(
        base_picture=BasePicture(header=ModuleHeader(name="TargetA", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)))
    )
    run = analyzer_workers.AnalyzerRun(
        cfg=_cfg(),
        target_name="TargetA",
        context=context,
        graph=ProjectGraph(),
        report_cache=None,
        report_cache_key=_cache_key,
        specs={"variables": cast(AnalyzerSpec, _spec())},
    )

    analyzer_workers.analyze_job(run, "variables")

    assert rewrites == []


def test_analyze_job_rewrites_a_legacy_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rewrites: list[object] = []
    report = _report()

    def fake_cache(_graph: object, **kwargs: object) -> object:
        on_hit = kwargs["on_cache_hit"]
        assert callable(on_hit)
        on_hit(False)
        return report

    monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_cache)
    monkeypatch.setattr(
        analyzer_workers,
        "_rewrite_typedef_issue_paths",
        lambda target, _base: rewrites.append(target),
    )
    context = AnalysisContext(
        base_picture=BasePicture(header=ModuleHeader(name="TargetA", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)))
    )
    run = analyzer_workers.AnalyzerRun(
        cfg=_cfg(),
        target_name="TargetA",
        context=context,
        graph=ProjectGraph(),
        report_cache=None,
        report_cache_key=_cache_key,
        specs={"variables": cast(AnalyzerSpec, _spec())},
    )

    analyzer_workers.analyze_job(run, "variables")

    assert rewrites == [report]


def test_unchanged_completeness_and_presentation_entries_are_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "TargetA.s"
    source.write_text("x := 1;", encoding="utf-8")
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
        )
    )
    cache = AnalysisReportCache(tmp_path / "caches")
    writes = 0
    real_save = cache_classes.cache_module._save_pickle_payload

    def counting_save(path: Path, payload: object) -> None:
        nonlocal writes
        writes += 1
        real_save(path, payload)

    monkeypatch.setattr(cache_classes.cache_module, "_save_pickle_payload", counting_save)
    record = checks_application._TargetCompletenessRecord(
        suppressed_diagnostics={"UNDEFINED_VARIABLE": 1},
        unavailable_libraries=(),
    )

    checks_application._save_completeness_record(
        cache,
        report_cache_key=_cache_key,
        graph=graph,
        record=record,
    )
    assert writes == 1
    checks_application._save_completeness_record(
        cache,
        report_cache_key=_cache_key,
        graph=graph,
        record=record,
    )
    assert writes == 1

    execution = TargetExecution(
        cfg=_cfg(),
        analyzers=(),
        per_target_analyzers=(),
        report_cache=cache,
        report_cache_key=_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=lambda _cfg, _bp, _graph: False,
        emit_line=lambda _line: None,
    )
    module = RunModuleRecord(name="TargetA")
    checks_execution._save_target_presentation(graph, execution=execution, module_tree=module)
    assert writes == 2
    checks_execution._save_target_presentation(graph, execution=execution, module_tree=module)
    assert writes == 2


def test_legacy_metadata_caches_fall_back_to_the_plain_save_entry(tmp_path: Path) -> None:
    source = tmp_path / "TargetA.s"
    source.write_text("x := 1;", encoding="utf-8")
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
        )
    )
    saved: list[tuple[str, object, bool]] = []

    class LegacyCache:
        def save(self, key: str, *, report: object, files: object, presented: bool) -> bool:
            del files
            saved.append((key, report, presented))
            return True

    record = checks_application._TargetCompletenessRecord(
        suppressed_diagnostics={"UNDEFINED_VARIABLE": 1},
        unavailable_libraries=(),
    )
    checks_application._save_completeness_record(
        cast(AnalysisReportCache, LegacyCache()),
        report_cache_key=_cache_key,
        graph=graph,
        record=record,
    )
    assert saved[-1] == ("project-key.@target-completeness", record, True)

    execution_without_cache = TargetExecution(
        cfg=_cfg(),
        analyzers=(),
        per_target_analyzers=(),
        report_cache=None,
        report_cache_key=_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=lambda _cfg, _bp, _graph: False,
        emit_line=lambda _line: None,
    )
    checks_execution._save_target_presentation(
        graph,
        execution=execution_without_cache,
        module_tree=RunModuleRecord(name="TargetA"),
    )
    assert len(saved) == 1

    legacy = LegacyCache()
    execution_with_legacy_cache = TargetExecution(
        cfg=_cfg(),
        analyzers=(),
        per_target_analyzers=(),
        report_cache=cast(AnalysisReportCache, legacy),
        report_cache_key=_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=lambda _cfg, _bp, _graph: False,
        emit_line=lambda _line: None,
    )
    checks_execution._save_target_presentation(
        graph,
        execution=execution_with_legacy_cache,
        module_tree=RunModuleRecord(name="TargetA"),
    )
    assert saved[-1][0] == "project-key.@target-presentation"
    assert saved[-1][2] is True


def test_the_cli_reuses_the_record_the_persisted_run_already_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = RunRecord(
        run_id="run-1",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        project_path="/work/demo.slproj",
    )
    result = ChecksRunResult(output_lines=(), run_id="run-1", stored_record=record)

    def fail_build(*_args: object, **_kwargs: object) -> RunRecord:
        raise AssertionError("a persisted result carries its stored record")

    monkeypatch.setattr(commands_module, "build_run_record", fail_build)

    assert commands_module._result_record(result, _cfg(), project_path="/work/demo.slproj") is record


def test_legacy_metadata_caches_receive_a_supplied_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "TargetA.s"
    source.write_text("x := 1;", encoding="utf-8")
    snapshot = cache_module.capture_manifest_snapshot([source])
    assert snapshot is not None
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
            analysis_manifest_snapshot=snapshot,
        )
    )
    saved: list[tuple[str, object, bool, object]] = []

    class LegacyCache:
        def save(
            self,
            key: str,
            *,
            report: object,
            files: object,
            presented: bool,
            snapshot: object = None,
        ) -> bool:
            del files
            saved.append((key, report, presented, snapshot))
            return True

    record = checks_application._TargetCompletenessRecord(
        suppressed_diagnostics={"UNDEFINED_VARIABLE": 1},
        unavailable_libraries=(),
    )
    checks_application._save_completeness_record(
        cast(AnalysisReportCache, LegacyCache()),
        report_cache_key=_cache_key,
        graph=graph,
        record=record,
    )
    assert saved[-1][0] == "project-key.@target-completeness"
    assert saved[-1][3] is snapshot

    execution = TargetExecution(
        cfg=_cfg(),
        analyzers=(),
        per_target_analyzers=(),
        report_cache=cast(AnalysisReportCache, LegacyCache()),
        report_cache_key=_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=lambda _cfg, _bp, _graph: False,
        emit_line=lambda _line: None,
    )
    checks_execution._save_target_presentation(
        graph,
        execution=execution,
        module_tree=RunModuleRecord(name="TargetA"),
    )
    assert saved[-1][0] == "project-key.@target-presentation"
    assert saved[-1][3] is snapshot
