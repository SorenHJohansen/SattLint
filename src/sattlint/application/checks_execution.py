"""Analyzer execution helpers for the checks pipeline."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter
from typing import Protocol, cast, runtime_checkable

from sattlint.parser_api import BasePicture, code_ext_candidates

from ..analyzers import registry as analyzer_registry_module
from ..analyzers.framework import (
    AnalysisSharedArtifacts,
    AnalyzerSpec,
    build_analysis_context,
)
from ..analyzers.shared.instance_paths import (
    is_typedef_segment,
    rewrite_typedef_paths,
    scoped_analysis_basepicture,
)
from ..cache import AnalysisReportCache, CacheManifest, ManifestSnapshot, UnitResultCache, get_cache_dir_or_none
from ..cache.decoding import as_object_mapping, as_sequence
from ..config.types import ConfigDict
from ..core import profiling as profiling_module
from ..core.debug import debug_enabled
from ..core.progress import AnalysisProgressEvent, ProgressCallback, ProgressPhase
from ..core.terminal import flush_stdout
from ..core.timings import NamedTimings, PhaseTiming, TimingBottleneck
from ..models.measurements import CounterSnapshot, StageTimings
from ..models.project_graph import ProjectGraph
from ..project import cache as report_cache_module
from ..project import loading as project_loading_module
from ..project.inventory import collect_inventory_files, load_mode_for_config
from ..reporting.target_report import normalize_report_target_name
from ..runs import RunModuleRecord
from ..utils.casefolding import unit_equal, unit_key
from . import analyzer_workers
from . import output as output_module
from .checks_records import snapshot_module_tree
from .checks_results import ChecksAnalyzerResult, ChecksTargetResult, ReportDetail
from .findings import FindingSourceIndex, build_source_index, extract_report_findings, locate_findings
from .snapshot_adapter import MemoizedSnapshotAdapter

__all__ = [
    "PRESENTATION_ENTRY_KEY",
    "AnalyzerExecution",
    "CachedTargetProbe",
    "TargetExecution",
    "TargetRunOutcome",
    "analyzer_summary_line",
    "emit_analyzer_detail",
    "execute_target",
    "get_enabled_analyzers",
    "iter_target_outcomes",
    "partition_analyzers",
    "probe_cached_targets",
    "run_per_run_analyzer",
]


@dataclass(frozen=True, slots=True)
class TargetExecution:
    """Dependencies already resolved by the checks entry point for one run."""

    cfg: ConfigDict
    analyzers: tuple[AnalyzerSpec, ...]
    per_target_analyzers: tuple[AnalyzerSpec, ...]
    report_cache: AnalysisReportCache | None
    report_cache_key: Callable[[str, str], str]
    profiler: profiling_module.ProfileRecorder
    target_is_library_fn: Callable[[ConfigDict, BasePicture, ProjectGraph], bool]
    emit_line: Callable[[str], None]
    # The module tree is an explicit opt-in for callers that consume the live
    # tree; stored run records omit it and rebuild navigation from findings.
    build_module_tree: bool = False
    progress: ProgressCallback | None = None
    #: How much of each analyzer's report the run emits and records.
    report_detail: ReportDetail = "full"
    #: Per-unit result cache for analyzers that declare per-unit granularity.
    #: ``None`` when ``--no-cache`` is active or the cache directory is unusable.
    unit_result_cache: UnitResultCache | None = None


@dataclass(frozen=True, slots=True)
class AnalyzerExecution:
    result: ChecksAnalyzerResult
    cancelled: bool = False


@dataclass(frozen=True, slots=True)
class TargetRunOutcome:
    target: ChecksTargetResult
    cancelled: bool = False


def get_enabled_analyzers() -> list[AnalyzerSpec]:
    return analyzer_registry_module.get_selectable_analyzers()


def _analyzer_failure_message(name: str, exc: Exception, *, debug: bool) -> str:
    """Describe a failed analyzer without putting internals in shared output."""
    return analyzer_workers.analyzer_failure_message(name, exc, debug=debug)


def _analysis_status_text(target_name: str, spec: AnalyzerSpec) -> str:
    return f"Analyzing {target_name}: {spec.name} ({spec.key})"


def _profile_analyzers_enabled() -> bool:
    return os.environ.get("SATTLINT_PROFILE_ANALYZERS", "").strip().casefold() in {"1", "true", "yes", "on"}


def _shared_artifact_profile_text(target_name: str, shared_artifacts: AnalysisSharedArtifacts) -> str:
    counters = shared_artifacts.counters
    return (
        "Analyzer reuse profile for "
        f"{target_name}: shared-artifact-holders={counters.shared_artifact_holders_created}, "
        f"variable-foundation-builds={counters.variable_foundation_builds}, "
        f"variable-root-traversals={counters.variable_root_traversals}, "
        f"local-env-builds={counters.local_env_builds}"
    )


def _finding_count(result: ChecksAnalyzerResult) -> int:
    return result.issue_count if result.issue_count is not None else len(result.findings)


def analyzer_summary_line(name: str, finding_count: int) -> str:
    """One concise line for an analyzer in summary mode."""
    noun = "finding" if finding_count == 1 else "findings"
    return f"{name}: {finding_count} {noun}"


def emit_analyzer_detail(
    result: ChecksAnalyzerResult,
    report_detail: ReportDetail,
    emit_line: Callable[[str], None],
) -> None:
    """Emit as much of one analyzer's report as the requested detail allows.

    A failed analyzer keeps its summary in every mode: the summary is stored on
    the run record and shown in Results, so suppressing it would hide the
    failure reason from a user who asked for less report text.
    """
    if result.status == "failed" and result.summary:
        emit_line(result.summary)
        return
    if report_detail == "full":
        if result.summary:
            emit_line(result.summary)
        return
    if report_detail == "summary":
        emit_line(analyzer_summary_line(result.name, _finding_count(result)))


def run_per_run_analyzer(
    spec: AnalyzerSpec,
    cfg: ConfigDict,
    *,
    report_detail: ReportDetail = "full",
) -> ChecksAnalyzerResult:
    started_at = perf_counter()
    try:
        context = build_analysis_context(
            cast(BasePicture, None),
            debug=debug_enabled(cfg),
            config=cfg,
            create_shared_artifacts=True,
            program_ast_loader=project_loading_module.load_program_ast,
            program_ast_batch_loader=project_loading_module.load_program_asts,
        )
        report = analyzer_registry_module.run_registry_analyzer(spec, context)
    except Exception as exc:  # noqa: BLE001 - a per-run failure should not abort the run
        return ChecksAnalyzerResult(
            key=spec.key,
            name=spec.name,
            status="failed",
            summary=_analyzer_failure_message(spec.name, exc, debug=debug_enabled(cfg)),
            issue_count=0,
            duration_ms=round((perf_counter() - started_at) * 1000, 3),
        )
    summary_text = report.summary() if report_detail == "full" else None
    findings = extract_report_findings(report, default_name=spec.name)
    return ChecksAnalyzerResult(
        key=spec.key,
        name=spec.name,
        status="completed",
        summary=summary_text,
        report_kind=type(report).__name__,
        issue_count=len(findings),
        findings=findings,
        duration_ms=round((perf_counter() - started_at) * 1000, 3),
    )


def partition_analyzers(analyzers: list[AnalyzerSpec]) -> tuple[list[AnalyzerSpec], list[AnalyzerSpec]]:
    per_target: list[AnalyzerSpec] = []
    per_run: list[AnalyzerSpec] = []
    for spec in analyzers:
        # ``AnalyzerSpec.scope`` defaults to per-target; a dispatch double may
        # omit it. Any other value is a wiring error, not a reason to drop the
        # analyzer from both passes without a word.
        scope = getattr(spec, "scope", "per-target")
        if scope == "per-target":
            per_target.append(spec)
        elif scope == "per-run":
            per_run.append(spec)
        else:
            raise ValueError(f"Analyzer {spec.key!r} declares an unsupported scope {scope!r}")
    return per_target, per_run


def _target_source_index(project_bp: BasePicture, graph: ProjectGraph) -> FindingSourceIndex:
    """Index the source files one loaded target's findings may name.

    The unit's own path comes from the graph's root origin, which is the exact
    file the loader parsed. A target whose origin the graph cannot name still
    resolves through its recorded file name when that name identifies one file.
    """
    paths = project_loading_module.source_paths_for_current_target(
        project_bp,
        graph,
        unit_equal_fn=unit_equal,
        unit_key_fn=unit_key,
    )
    unit_file = next(iter(paths)) if len(paths) == 1 else None
    index = build_source_index(unit_file=unit_file, source_files=graph.view.source_files())
    return index.with_unit_file_name(getattr(project_bp, "origin_file", None))


def _located_result(result: ChecksAnalyzerResult, source_index: FindingSourceIndex) -> ChecksAnalyzerResult:
    """Attach the source file to every finding of one analyzer result."""
    if not result.findings:
        return result
    located = locate_findings(result.findings, source_index)
    if located == result.findings:
        return result
    return replace(result, findings=located)


def _configured_source_files(
    cfg: ConfigDict,
    *,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> tuple[dict[str, str], tuple[Path, ...]]:
    """The active-mode code files under configured roots, keyed by unit name.

    A warm run proves a target current without loading its graph, so it cannot
    ask the parsed target where its file is. The parser session inventory
    supplies the root listing and unit identity in the same order the loader
    resolves targets, without a SattLint ``iterdir`` scan.

    An unreadable root answers nothing rather than failing the run: the loader
    reports that root with its own error when the target is loaded.
    """
    resolve_cache_dir = get_cache_dir_or_none if get_cache_dir_fn is None else get_cache_dir_fn
    session = project_loading_module.active_parser_session(cfg, cache_dir=resolve_cache_dir())
    try:
        files, _roots = collect_inventory_files(cfg, session=session)
    except OSError:
        return {}, ()
    active_suffixes = frozenset(extension.lower() for extension in code_ext_candidates(load_mode_for_config(cfg)))
    chosen: dict[str, Path] = {}
    for file in files:
        if not file.unit_name_valid or file.extension.lower() not in active_suffixes:
            continue
        chosen.setdefault(file.unit_identity.key, file.path)
    ordered = sorted(chosen.items(), key=lambda item: (item[0], str(item[1])))
    files_by_target = {key: str(path) for key, path in ordered}
    return files_by_target, tuple(path for _key, path in ordered)


def _run_target_analyzer(
    run: analyzer_workers.AnalyzerRun,
    spec: AnalyzerSpec,
    execution: TargetExecution,
    analyzer_timings_ms: dict[str, float],
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]],
    *,
    analyzer_index: int,
    analyzer_total: int,
    source_index: FindingSourceIndex,
    compute_fn: Callable[[], analyzer_workers.AnalyzerJobResult],
) -> AnalyzerExecution:
    """Run one analyzer, print its section, and record its timing.

    ``compute_fn`` runs the analyzer in this process, so its printed output goes
    straight to the console and the recorded timings match the report.
    """
    if execution.progress is not None:
        execution.progress(
            AnalysisProgressEvent(
                phase=ProgressPhase.ANALYZING,
                target_name=run.target_name,
                analyzer_index=analyzer_index,
                analyzer_total=analyzer_total,
                analyzer_name=str(spec.name),
                analyzer_key=spec.key,
            )
        )
    execution.emit_line(f"\n=== {spec.name} ({spec.key}) ===")
    flush_stdout()
    analyzer_started_at = perf_counter()
    try:
        job = output_module.run_with_live_status(_analysis_status_text(run.target_name, spec), compute_fn)
    except Exception as exc:  # noqa: BLE001 - report and keep the run going
        analyzer_timings_ms[spec.key] = round((perf_counter() - analyzer_started_at) * 1000, 3)
        message = _analyzer_failure_message(str(spec.name), exc, debug=debug_enabled(execution.cfg))
        execution.emit_line(f"❌ {message}")
        return AnalyzerExecution(
            result=ChecksAnalyzerResult(
                key=spec.key,
                name=str(spec.name),
                status="failed",
                summary=message,
                issue_count=0,
                duration_ms=analyzer_timings_ms[spec.key],
            )
        )
    except KeyboardInterrupt:
        analyzer_timings_ms[spec.key] = round((perf_counter() - analyzer_started_at) * 1000, 3)
        return AnalyzerExecution(
            result=ChecksAnalyzerResult(
                key=spec.key,
                name=str(spec.name),
                status="cancelled",
                duration_ms=analyzer_timings_ms[spec.key],
            ),
            cancelled=True,
        )
    if job.result.duration_ms is not None:
        analyzer_timings_ms[spec.key] = job.result.duration_ms
    if job.phase_timings_ms:
        analyzer_phase_timings_ms[spec.key] = job.phase_timings_ms
    emit_analyzer_detail(job.result, execution.report_detail, execution.emit_line)
    return AnalyzerExecution(result=_located_result(job.result, source_index))


def _iter_analyzer_executions(
    run: analyzer_workers.AnalyzerRun,
    specs: tuple[AnalyzerSpec, ...],
    execution: TargetExecution,
    analyzer_timings_ms: dict[str, float],
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]],
    *,
    source_index: FindingSourceIndex,
) -> Generator[AnalyzerExecution]:
    """Yield one execution per analyzer, in the run's declared order.

    The run executes in this process, one analyzer at a time. The
    ``variables``, ``datatype-fields``, and ``same-cycle`` group stays adjacent
    in producer order with ``variables`` first, so later passes reuse the
    artifact the first one published.
    """
    specs_by_key = {spec.key: spec for spec in specs}
    ordered_keys = [key for job in analyzer_workers.analyzer_jobs(tuple(specs_by_key)) for key in job]
    analyzer_total = len(ordered_keys)
    for analyzer_index, key in enumerate(ordered_keys, start=1):
        spec = specs_by_key[key]
        yield _run_target_analyzer(
            run,
            spec,
            execution,
            analyzer_timings_ms,
            analyzer_phase_timings_ms,
            analyzer_index=analyzer_index,
            analyzer_total=analyzer_total,
            source_index=source_index,
            compute_fn=lambda key=key: analyzer_workers.analyze_job(run, key),
        )


def _analyzer_phase_bottleneck(
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]],
) -> TimingBottleneck | None:
    bottleneck: TimingBottleneck | None = None
    for analyzer_key, phase_timings in analyzer_phase_timings_ms.items():
        candidate = profiling_module.bottleneck_from_phase_timings(
            phase_timings,
            kind="analyzer-phase",
            analyzer_key=analyzer_key,
        )
        if candidate is None:
            continue
        if bottleneck is None or candidate.duration_ms > bottleneck.duration_ms:
            bottleneck = candidate
    return bottleneck


def _target_profiler_payload(
    execution: TargetExecution,
    analyzer_timings_ms: dict[str, float],
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]],
    stage_timings_ms: NamedTimings,
    graphics_timings_ms: NamedTimings,
    analyzer_bottleneck: TimingBottleneck | None,
    analyzer_phase_bottleneck: TimingBottleneck | None,
    counters: CounterSnapshot | None = None,
    pipeline_stages: StageTimings | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "selected_analyzers": [spec.key for spec in execution.analyzers],
        "analyzer_timings_ms": dict(analyzer_timings_ms),
    }
    if stage_timings_ms:
        payload["stage_timings_ms"] = stage_timings_ms.to_dict()
    if graphics_timings_ms:
        payload["graphics_timings_ms"] = graphics_timings_ms.to_dict()
    if counters is not None:
        payload["counters"] = counters.to_dict()
    if pipeline_stages:
        payload["pipeline_stage_timings_ms"] = pipeline_stages.to_dict()
    if analyzer_phase_timings_ms:
        payload["analyzer_phase_timings_ms"] = {
            analyzer_key: [phase.to_dict() for phase in phase_timings]
            for analyzer_key, phase_timings in analyzer_phase_timings_ms.items()
        }
    if analyzer_bottleneck is not None:
        payload["analyzer_bottleneck"] = analyzer_bottleneck.to_dict()
        payload["bottleneck_kind"] = "analyzer"
        payload["bottleneck"] = analyzer_bottleneck.to_dict()
    if analyzer_phase_bottleneck is not None:
        payload["analyzer_phase_bottleneck"] = analyzer_phase_bottleneck.to_dict()
        payload["bottleneck_kind"] = "analyzer-phase"
        payload["bottleneck"] = analyzer_phase_bottleneck.to_dict()
    return payload


@dataclass(frozen=True, slots=True)
class _PresentedReportCache:
    """Store each report in the form the target run presents it.

    A report can name a module type by its synthetic definition path until the
    instance-path rewrite maps it to a real invocation in the analyzed picture.
    Saving the presented form keeps that mapping with the entry that already
    depends on the same picture, so a later warm run reproduces the finding
    without rebuilding the module tree.
    """

    inner: AnalysisReportCache
    base_picture: BasePicture

    def load(self, key: str) -> object | None:
        return self.inner.load(key)

    def validate(self, payload: object, *, fast: bool = False) -> bool:
        return self.inner.validate(payload, fast=fast)

    def save(
        self,
        key: str,
        *,
        report: object,
        files: Iterable[Path],
        presented: bool = False,
        snapshot: CacheManifest | ManifestSnapshot | None = None,
    ) -> bool:
        for attribute in ("issues", "hits"):
            records = getattr(report, attribute, None)
            if not as_sequence(records) or not isinstance(records, list):
                continue
            setattr(
                report,
                attribute,
                rewrite_typedef_paths(records, self.base_picture),
            )
        return self.inner.save(key, report=report, files=files, presented=True, snapshot=snapshot)


@dataclass(frozen=True, slots=True)
class _TargetPresentation:
    """The graph-derived part of one stored target record.

    A stored run record navigates a target's modules, and the tree that backs
    that navigation can only be built from a loaded graph. It is cached next to
    the analyzer reports that share the same file snapshot, so a warm stored run
    reuses it instead of loading every target just to rebuild the same tree.
    """

    module: RunModuleRecord


#: Reserved report-cache entry that carries a target's presentation. The key
#: space is the analyzer key space, so the reserved name is not a selectable
#: analyzer and can never collide with a real report.
PRESENTATION_ENTRY_KEY = "@target-presentation"


def _presentation_cache_key(
    report_cache_key: Callable[[str, str], str],
    project_key: str,
) -> str:
    return report_cache_key(project_key, PRESENTATION_ENTRY_KEY)


def _save_target_presentation(
    graph: ProjectGraph,
    *,
    execution: TargetExecution,
    module_tree: RunModuleRecord,
    snapshot: ManifestSnapshot | None = None,
) -> None:
    """Store a target's module tree beside its reports, best effort."""
    if execution.report_cache is None:
        return
    metadata = report_cache_module.graph_analysis_cache_metadata(graph)
    if metadata is None:
        return
    project_key, manifest_files = metadata
    if snapshot is None:
        snapshot = graph.cache_provenance.analysis_manifest_snapshot
    cache = execution.report_cache
    key = _presentation_cache_key(execution.report_cache_key, project_key)
    save_if_changed = getattr(cache, "save_if_changed", None)
    if callable(save_if_changed):
        if snapshot is None:
            save_if_changed(
                key,
                report=_TargetPresentation(module=module_tree),
                files=manifest_files,
                presented=True,
            )
        else:
            save_if_changed(
                key,
                report=_TargetPresentation(module=module_tree),
                files=manifest_files,
                presented=True,
                snapshot=snapshot,
            )
        return
    if snapshot is None:
        cache.save(
            key,
            report=_TargetPresentation(module=module_tree),
            files=manifest_files,
            presented=True,
        )
        return
    cache.save(
        key,
        report=_TargetPresentation(module=module_tree),
        files=manifest_files,
        presented=True,
        snapshot=snapshot,
    )


def _load_target_presentation(payload_map: Mapping[object, object]) -> RunModuleRecord | None:
    """Read a presentation entry that its own manifest has already proven."""
    presentation = payload_map.get("report")
    if not isinstance(presentation, _TargetPresentation):
        return None
    return presentation.module


def _is_base_picture(value: object) -> bool:
    """Whether a loaded target is a real base picture rather than a stand-in.

    A loader, or a caller-supplied test double, may hand over an
    attribute-compatible stand-in, and a module-tree snapshot needs the real
    node.
    """
    return isinstance(value, BasePicture)


def execute_target(
    target_name: str,
    project_bp: BasePicture,
    graph: ProjectGraph,
    *,
    execution: TargetExecution,
    load_duration_ms: float | None = None,
) -> TargetRunOutcome:
    target_analyzers: list[ChecksAnalyzerResult] = []
    target_started_at = perf_counter()
    analyzer_timings_ms: dict[str, float] = {}
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]] = {}
    stage_timings_ms = profiling_module.normalize_named_timings_ms(graph.timings.load_stage_timings, scale=1000.0)
    graphics_timings_ms = profiling_module.normalize_named_timings_ms(
        graph.timings.graphics_load_timings,
        scale=1000.0,
    )
    counter_snapshot = graph.counters
    pipeline_stages = graph.stage_timings or None
    is_library = execution.target_is_library_fn(execution.cfg, project_bp, graph)
    module_tree = (
        snapshot_module_tree(project_bp, graph, target_name)
        if execution.build_module_tree and _is_base_picture(project_bp)
        else None
    )
    analysis_bp = scoped_analysis_basepicture(
        project_bp,
        analyzed_target_is_library=is_library,
        graph=graph,
    )
    context = build_analysis_context(
        analysis_bp,
        graph=graph,
        debug=debug_enabled(execution.cfg),
        target_is_library=is_library,
        config=execution.cfg,
        create_shared_artifacts=True,
    )
    execution.emit_line(f"\n=== Target: {target_name} ===")
    flush_stdout()
    # The report cache is read and written only through ``load``, ``validate``,
    # and ``save`` here, so the presenting adapter is the cache this run uses.
    report_cache: AnalysisReportCache | None = (
        None
        if execution.report_cache is None
        else cast(
            AnalysisReportCache,
            _PresentedReportCache(execution.report_cache, analysis_bp),
        )
    )
    snapshot_cache = report_cache_module.ManifestSnapshotCache() if report_cache is not None else None
    target_snapshot = graph.cache_provenance.analysis_manifest_snapshot
    if snapshot_cache is not None:
        report_cache_module.seed_manifest_snapshot_cache(graph, snapshot_cache)
    run = analyzer_workers.AnalyzerRun(
        cfg=execution.cfg,
        target_name=target_name,
        context=context,
        graph=graph,
        report_cache=report_cache,
        report_cache_key=execution.report_cache_key,
        specs={spec.key: spec for spec in execution.per_target_analyzers},
        report_detail=execution.report_detail,
        snapshot_cache=snapshot_cache,
        unit_result_cache=execution.unit_result_cache,
        # One memoizing adapter per target run, shared by every analyzer, so
        # the datecode digests compute once per unit per run. Only needed when
        # the per-unit result cache can compute coordinates at all.
        snapshot_adapter=(MemoizedSnapshotAdapter(graph.project) if execution.unit_result_cache is not None else None),
    )
    executions = _iter_analyzer_executions(
        run,
        execution.per_target_analyzers,
        execution,
        analyzer_timings_ms,
        analyzer_phase_timings_ms,
        source_index=_target_source_index(project_bp, graph),
    )
    for outcome in executions:
        target_analyzers.append(outcome.result)
        if not outcome.cancelled:
            continue
        execution.profiler.emit(
            operation="checks",
            target_name=target_name,
            duration_ms=(perf_counter() - target_started_at) * 1000,
            cancelled=True,
            payload={
                "selected_analyzers": [selected.key for selected in execution.analyzers],
                "analyzer_timings_ms": dict(analyzer_timings_ms),
            },
        )
        return TargetRunOutcome(
            target=ChecksTargetResult(
                target_name=target_name,
                is_library=is_library,
                analyzers=tuple(target_analyzers),
                module=module_tree,
                stage_timings_ms=stage_timings_ms or None,
                graphics_timings_ms=graphics_timings_ms or None,
                load_duration_ms=load_duration_ms,
                counters=counter_snapshot,
            ),
            cancelled=True,
        )
    if module_tree is not None:
        # Stored beside the reports that share this target's file snapshot: a
        # warm stored run reuses the tree instead of loading the graph to
        # rebuild it. The same validated load-time proof keys the write.
        _save_target_presentation(
            graph,
            execution=execution,
            module_tree=module_tree,
            snapshot=target_snapshot,
        )
    analyzer_bottleneck = profiling_module.bottleneck_from_named_timings(analyzer_timings_ms, kind="analyzer")
    analyzer_phase_bottleneck = _analyzer_phase_bottleneck(analyzer_phase_timings_ms)
    execution.profiler.emit(
        operation="checks",
        target_name=target_name,
        duration_ms=(perf_counter() - target_started_at) * 1000,
        success=True,
        payload=_target_profiler_payload(
            execution,
            analyzer_timings_ms,
            analyzer_phase_timings_ms,
            stage_timings_ms,
            graphics_timings_ms,
            analyzer_bottleneck,
            analyzer_phase_bottleneck,
            counter_snapshot,
            pipeline_stages,
        ),
    )
    shared_artifact_profile: str | None = None
    if _profile_analyzers_enabled() and context.shared_artifacts is not None:
        shared_artifact_profile = _shared_artifact_profile_text(target_name, context.shared_artifacts)
        execution.emit_line(shared_artifact_profile)
    return TargetRunOutcome(
        target=ChecksTargetResult(
            target_name=target_name,
            is_library=is_library,
            analyzers=tuple(target_analyzers),
            module=module_tree,
            stage_timings_ms=stage_timings_ms or None,
            graphics_timings_ms=graphics_timings_ms or None,
            analyzer_bottleneck=analyzer_bottleneck,
            analyzer_phase_bottleneck=analyzer_phase_bottleneck,
            shared_artifact_profile=shared_artifact_profile,
            load_duration_ms=load_duration_ms,
            counters=counter_snapshot,
        )
    )


@dataclass(frozen=True, slots=True)
class CachedTargetProbe:
    """One target whose analyzer reports were proven current without a load."""

    result: ChecksTargetResult
    load_duration_ms: float
    #: The project cache key the probe already computed, reused for metadata.
    project_key: str = ""


# A report saved before the presented form was stored still names a module type
# by its synthetic definition path. Reproducing that finding needs the target's
# module tree, which a cache hit cannot rebuild without loading the graph, so
# such an entry takes the full path once and is then stored in its presented
# form. The marker mirrors the rewrite in ``analyzers.shared.instance_paths``.
def _report_needs_instance_path_rewrite(report: object) -> bool:
    """Whether a cached report names a definition path a load would rewrite."""
    for attribute in ("issues", "hits"):
        records = getattr(report, attribute, None)
        if not as_sequence(records) or not isinstance(records, list):
            continue
        for record in records:
            module_path = getattr(record, "module_path", None)
            if not as_sequence(module_path):
                continue
            if any(isinstance(segment, str) and is_typedef_segment(segment) for segment in module_path):
                return True
    return False


def _ordered_per_target_specs(specs: Sequence[AnalyzerSpec]) -> tuple[AnalyzerSpec, ...]:
    """Apply the run's analyzer grouping order to a selected analyzer set."""
    specs_by_key = {spec.key: spec for spec in specs}
    ordered_keys = [key for job in analyzer_workers.analyzer_jobs(tuple(specs_by_key)) for key in job]
    return tuple(specs_by_key[key] for key in ordered_keys)


def _probe_module_tree(payload: object) -> RunModuleRecord | None:
    """A target's cached module tree from an already proven payload.

    The batch load proved the entry current, so a returned tree describes the
    bytes this run would parse.
    """
    payload_map = payload if as_object_mapping(payload) else None
    if payload_map is None or "report" not in payload_map:
        return None
    return _load_target_presentation(payload_map)


@runtime_checkable
class _SummaryReport(Protocol):
    """A cached report whose summary the run record can read."""

    def summary(self) -> str: ...


def _summary_text(report: object) -> str | None:
    """The report's summary, or ``None`` when the payload is not a report."""
    if not isinstance(report, _SummaryReport):
        return None
    summary = report.summary
    if not callable(summary):
        return None
    return str(summary())


def _probe_target(
    cfg: ConfigDict,
    target_name: str,
    *,
    specs: Sequence[AnalyzerSpec],
    target_names: Sequence[str],
    report_cache: AnalysisReportCache,
    report_cache_key: Callable[[str, str], str],
    project_cache_key_fn: Callable[[ConfigDict, str], str],
    source_index: FindingSourceIndex,
    build_module_tree: bool = False,
    report_detail: ReportDetail = "full",
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> ChecksTargetResult | None:
    """Build a target's result from proven-current reports, or ``None``.

    ``None`` means the cache could not prove the whole target, so the caller
    must load and analyze it exactly as before. Every check here is a reason to
    decline the short cut, never a reason to run an analyzer against no graph.
    """
    resolve_cache_dir = get_cache_dir_or_none if get_cache_dir_fn is None else get_cache_dir_fn
    cache_dir = resolve_cache_dir()
    try:
        project_loading_module.validate_target_inputs(
            cfg,
            target_name=target_name,
            target_names=target_names,
            cache_dir=cache_dir,
        )
    except (OSError, RuntimeError, ValueError):
        # The loader reports this failure against the target; proving the
        # reports current must not hide it.
        return None

    # Classification needs only discovery, so an unclassifiable target declines
    # before any report payload is read or deserialized.
    is_library = project_loading_module.target_is_library_by_name(
        cfg,
        target_name,
        cache_dir=cache_dir,
    )
    if is_library is None:
        # Classification is part of the target result, and discovery could not
        # answer it, so the graph path must produce it.
        return None

    project_key = project_cache_key_fn(cfg, target_name)
    cache_keys = [(spec, report_cache_key(project_key, spec.key)) for spec in specs]
    presentation_key = _presentation_cache_key(report_cache_key, project_key) if build_module_tree else None
    load_keys = [cache_key for _spec, cache_key in cache_keys]
    if presentation_key is not None:
        load_keys.append(presentation_key)

    payloads = report_cache.load_many_if_current(load_keys)
    if payloads is None:
        return None

    module: RunModuleRecord | None = None
    if presentation_key is not None:
        module = _probe_module_tree(payloads.get(presentation_key))
        if module is None:
            return None

    analyzer_results: list[ChecksAnalyzerResult] = []
    analyzer_timings_ms: dict[str, float] = {}
    analyzer_phase_timings_ms: dict[str, tuple[PhaseTiming, ...]] = {}
    for spec, cache_key in cache_keys:
        started_at = perf_counter()
        loaded_payload = payloads.get(cache_key)
        payload_map = loaded_payload if as_object_mapping(loaded_payload) else None
        if payload_map is None or "report" not in payload_map:
            return None

        report = payload_map["report"]
        if payload_map.get("presented") is not True and _report_needs_instance_path_rewrite(report):
            # This entry predates the presented form. Keeping it would make
            # every run fall back forever, because a hit never rewrites what it
            # returns, so drop every entry for the target and let the full path
            # rebuild them once with ``presented`` set.
            for _spec, stale_key in cache_keys:
                report_cache.clear(stale_key)
            return None
        report = normalize_report_target_name(report, target_name)
        if report_detail == "full":
            summary_text = _summary_text(report)
            if summary_text is None:
                return None
        else:
            # The report is still the payload a consumer reads findings from;
            # only its summary is skipped so a concise run does not build it.
            if not isinstance(report, _SummaryReport) or not callable(report.summary):
                return None
            summary_text = None
        findings = locate_findings(extract_report_findings(report, default_name=target_name), source_index)
        duration_ms = round((perf_counter() - started_at) * 1000, 3)
        analyzer_timings_ms[spec.key] = duration_ms
        phase_timings = profiling_module.normalize_phase_timings_ms(getattr(report, "phase_timings", None))
        if phase_timings:
            analyzer_phase_timings_ms[spec.key] = phase_timings
        analyzer_results.append(
            ChecksAnalyzerResult(
                key=spec.key,
                name=str(spec.name),
                status="completed",
                summary=summary_text,
                report_kind=type(report).__name__,
                issue_count=len(findings),
                findings=findings,
                duration_ms=duration_ms,
                phase_timings_ms=phase_timings,
            )
        )

    return ChecksTargetResult(
        target_name=target_name,
        is_library=is_library,
        analyzers=tuple(analyzer_results),
        module=module,
        analyzer_bottleneck=profiling_module.bottleneck_from_named_timings(analyzer_timings_ms, kind="analyzer"),
        analyzer_phase_bottleneck=_analyzer_phase_bottleneck(analyzer_phase_timings_ms),
    )


def probe_cached_targets(
    cfg: ConfigDict,
    target_names: Sequence[str],
    *,
    execution: TargetExecution,
    project_cache_key_fn: Callable[[ConfigDict, str], str],
    refresh_ast: bool = False,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> dict[str, CachedTargetProbe]:
    """Prove which targets a warm run can report without loading their graphs.

    A target is proven only when every selected per-target analyzer has a
    report entry whose file snapshot still matches and whose report needs no
    graph-derived rewrite. A run that explicitly consumes a live module tree
    also needs the cached tree with those reports; otherwise that target takes
    the full path. A profile record is never cached, so profiling disables the
    short cut for the whole run.
    """
    if refresh_ast or execution.report_cache is None:
        return {}
    if _profile_analyzers_enabled() or profiling_module.is_profiling_enabled():
        return {}
    specs = _ordered_per_target_specs(execution.per_target_analyzers)
    if not specs or not target_names:
        return {}
    report_cache = execution.report_cache
    target_list = list(target_names)
    resolve_cache_dir = get_cache_dir_or_none if get_cache_dir_fn is None else get_cache_dir_fn
    files_by_target, source_files = _configured_source_files(cfg, get_cache_dir_fn=resolve_cache_dir)
    base_source_index = build_source_index(unit_file=None, source_files=source_files)

    probes: dict[str, CachedTargetProbe] = {}
    for target_name in target_list:
        started_at = perf_counter()
        target_project_key = ""

        def project_key_for_target(key_cfg: ConfigDict, name: str) -> str:
            nonlocal target_project_key
            target_project_key = project_cache_key_fn(key_cfg, name)
            return target_project_key

        result = _probe_target(
            cfg,
            target_name,
            specs=specs,
            target_names=target_list,
            report_cache=report_cache,
            report_cache_key=execution.report_cache_key,
            project_cache_key_fn=project_key_for_target,
            source_index=replace(
                base_source_index,
                unit_file=files_by_target.get(unit_key(target_name)),
            ),
            build_module_tree=execution.build_module_tree,
            report_detail=execution.report_detail,
            get_cache_dir_fn=resolve_cache_dir,
        )
        if result is None:
            continue
        probes[target_name] = CachedTargetProbe(
            result=result,
            load_duration_ms=round((perf_counter() - started_at) * 1000, 3),
            project_key=target_project_key,
        )
    return probes


def _emit_cached_target(probe: CachedTargetProbe, execution: TargetExecution) -> ChecksTargetResult:
    """Print a proven-cached target's sections exactly like an analyzed one."""
    result = probe.result
    execution.emit_line(f"\n=== Target: {result.target_name} ===")
    for analyzer in result.analyzers:
        execution.emit_line(f"\n=== {analyzer.name} ({analyzer.key}) ===")
        emit_analyzer_detail(analyzer, execution.report_detail, execution.emit_line)
    flush_stdout()
    return replace(result, load_duration_ms=probe.load_duration_ms)


def iter_target_outcomes(
    target_names: Sequence[str],
    loaded_projects: Iterable[tuple[str, BasePicture, ProjectGraph]],
    *,
    execution: TargetExecution,
    cached: Mapping[str, CachedTargetProbe],
) -> Generator[TargetRunOutcome]:
    """Yield every target's outcome in configured order.

    A target the probe proved current is yielded without loading or converting
    a graph. Every other target comes from ``loaded_projects`` and runs through
    :func:`execute_target`, which is the fallback for a changed file, a changed
    analyzer setting, an unproven report, or a load failure.
    """
    order = {unit_key(name): index for index, name in enumerate(target_names)}
    cached_by_key = {unit_key(name): probe for name, probe in cached.items()}
    pending = sorted((order.get(key, len(order)), key) for key in cached_by_key)
    pending_index = 0

    def take_cached_before(limit: int) -> Generator[TargetRunOutcome]:
        nonlocal pending_index
        while pending_index < len(pending) and pending[pending_index][0] < limit:
            probe = cached_by_key.pop(pending[pending_index][1], None)
            pending_index += 1
            if probe is not None:
                yield TargetRunOutcome(target=_emit_cached_target(probe, execution))

    loaded_iterator = iter(loaded_projects)
    while True:
        load_started_at = perf_counter()
        try:
            target_name, project_bp, graph = next(loaded_iterator)
        except StopIteration:
            break
        load_duration_ms = round((perf_counter() - load_started_at) * 1000, 3)
        target_index = order.get(unit_key(target_name), len(order))
        yield from take_cached_before(target_index)
        probe = cached_by_key.pop(unit_key(target_name), None)
        if probe is not None:
            # A loader that does not know the skip set (a test double, or a
            # caller-supplied iterator) still yields the target; the proven
            # result wins and its loaded graph is dropped.
            yield TargetRunOutcome(target=_emit_cached_target(probe, execution))
            del project_bp, graph
            continue
        outcome = execute_target(
            target_name,
            project_bp,
            graph,
            execution=execution,
            load_duration_ms=load_duration_ms,
        )
        del project_bp, graph
        yield outcome
        if outcome.cancelled:
            return
    yield from take_cached_before(len(order) + 1)
