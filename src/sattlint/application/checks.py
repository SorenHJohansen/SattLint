"""Checks runner for the application layer.

Runs the selected analyzers across every loaded target and folds the per-target
and per-analyzer results into a ``ChecksRunResult``.  Elevated from the old flat
``app_analysis`` / ``_app_analysis_checks`` modules as part of the Phase 2
layered refactor.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from sattlint.parser_api import BasePicture

from .. import config as config_module
from ..analyzers import registry as analysis_dispatch_module
from ..analyzers.framework import AnalyzerSpec
from ..cache import (
    AnalysisReportCache,
    ManifestSnapshot,
    UnitResultCache,
    build_unit_result_cache,
    cache_dir_is_writable,
    compute_analysis_report_cache_key,
    get_cache_dir_or_none,
)
from ..cache.decoding import as_object_mapping
from ..config import analysis as config_analysis
from ..config.types import ConfigDict
from ..config.validation import target_exists
from ..core import profiling as profiling_module
from ..core.debug import debug_enabled
from ..core.progress import AnalysisProgressEvent, ProgressCallback, ProgressPhase
from ..core.terminal import flush_stdout
from ..models.load_diagnostics import SuppressedParserDiagnostic
from ..models.project_graph import ProjectGraph
from ..project import cache as report_cache_module
from ..project import loading as project_loading_module
from ..project.support import LoadFailureDetail
from ..utils.casefolding import unit_key
from . import checks_execution, checks_records
from . import output as output_module
from . import project as project_application
from .checks_execution import (
    PRESENTATION_ENTRY_KEY,
    TargetExecution,
    emit_analyzer_detail,
    partition_analyzers,
    run_per_run_analyzer,
)
from .checks_records import build_run_record
from .checks_results import (
    AnalyzerFailure,
    ChecksAnalyzerResult,
    ChecksRunResult,
    ChecksTargetResult,
    LoadFailureLog,
    ReportDetail,
    TargetCompleteness,
    TargetLoadFailure,
    build_run_result,
)

__all__ = [
    "AnalyzerFailure",
    "ChecksAnalyzerResult",
    "ChecksRunResult",
    "ChecksTargetResult",
    "ReportDetail",
    "TargetCompleteness",
    "TargetLoadFailure",
    "_iter_loaded_projects",
    "active_report_versions",
    "build_run_record",
    "collect_run_checks_result",
    "run_checks",
    "run_checks_result",
]

LoadedProject = project_application.LoadedProject


def _iter_loaded_projects(
    cfg: ConfigDict,
    *,
    refresh_ast: bool = False,
    failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
    emit_output_fn: Callable[..., None] | None = None,
    progress_fn: ProgressCallback | None = None,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> Iterator[LoadedProject]:
    return project_application.iter_loaded_projects(
        cfg,
        refresh_ast=refresh_ast,
        failure_sink=failure_sink,
        emit_output_fn=project_application.emit_output if emit_output_fn is None else emit_output_fn,
        progress_fn=progress_fn,
        get_cache_dir_fn=get_cache_dir_fn,
    )


def _target_is_library(cfg: ConfigDict, project_bp: BasePicture, graph: ProjectGraph) -> bool:
    return project_application.target_is_library(cfg, project_bp, graph)


def _cache_read_only_from_config(cfg: ConfigDict) -> bool:
    """Whether the analysis config requests read-only cache mode.

    Reads ``analysis.cache_read_only`` from the project configuration. The
    key is optional; a missing or non-boolean value means read-write.
    """
    analysis = cast(object, cfg.get("analysis"))
    if not isinstance(analysis, Mapping):
        return False
    section = cast(Mapping[str, object], analysis)
    value = section.get("cache_read_only")
    return value is True


def _unit_result_cache_bounds_from_config(cfg: ConfigDict) -> tuple[int, int]:
    """The per-unit result cache eviction bounds from the analysis config.

    Reads ``analysis.unit_result_cache_max_size_bytes`` and
    ``analysis.unit_result_cache_max_age_seconds``. Missing or invalid values
    fall back to the defaults from ``sattlint.config.analysis``.
    """
    return (
        config_analysis.unit_result_cache_max_size_bytes(cfg),
        config_analysis.unit_result_cache_max_age_seconds(cfg),
    )


def _missing_configured_targets(cfg: ConfigDict) -> tuple[str, ...]:
    """Configured targets whose source the loader cannot find."""
    return tuple(
        target_name
        for target_name in project_application.get_analyzed_targets(cfg)
        if not target_exists(target_name, cfg)
    )


def _self_check_config(cfg: ConfigDict, missing: tuple[str, ...]) -> ConfigDict:
    """The configuration the preflight should judge.

    A missing target is a per-target load failure, reported beside the targets
    that did load. The preflight must not abort the whole run for it, so it
    judges the configuration for the targets that can be loaded. The full
    configuration still reaches the loader, which records the missing target as
    a failure and finishes the others.
    """
    if not missing:
        return cfg
    missing_keys = {unit_key(name) for name in missing}
    remaining = [
        target_name
        for target_name in project_application.get_analyzed_targets(cfg)
        if unit_key(target_name) not in missing_keys
    ]
    return cast(ConfigDict, {**cfg, "analyzed_programs_and_libraries": remaining})


def _run_self_check_preflight(
    cfg: ConfigDict,
    *,
    self_check_fn: Callable[[Mapping[str, object]], bool] | None,
    selected_analyzers: tuple[str, ...] = (),
) -> tuple[bool, list[str]]:
    if self_check_fn is None:
        return True, []
    # The merged config deliberately omits the selected analyzer list, but the
    # self-check needs it to decide whether an optional directory is required.
    # ``analyzers`` is injected from the project for checks and is not a
    # persisted config key, so the table stays a plain mapping.
    check_cfg: Mapping[str, object] = {**cfg, "analyzers": list(selected_analyzers)}
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        ok = self_check_fn(check_cfg)
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    return ok, lines


def _emit_self_check_failure(
    lines: list[str],
    emit_line: Callable[[str], None],
) -> None:
    for self_check_line in lines:
        emit_line(self_check_line)
    emit_line("❌ Self-check failed. Analysis aborted before the checks pipeline started.")
    emit_line("Fix the reported issues and rerun.")
    flush_stdout()


def _iter_per_run_analyzer_results(
    analyzers: list[AnalyzerSpec],
    cfg: ConfigDict,
    emit_line: Callable[[str], None],
    *,
    profiler: profiling_module.ProfileRecorder | None = None,
    progress: ProgressCallback | None = None,
    report_detail: ReportDetail = "full",
) -> Iterator[ChecksTargetResult]:
    """Yield each per-run result as soon as it finishes.

    A cancellation in a later analyzer must keep the results already produced,
    so the caller appends as it iterates instead of receiving one final tuple.
    """
    analyzer_total = len(analyzers)
    for analyzer_index, per_run_spec in enumerate(analyzers, start=1):
        if progress is not None:
            progress(
                AnalysisProgressEvent(
                    phase=ProgressPhase.ANALYZING,
                    project_wide_total=analyzer_total,
                    analyzer_index=analyzer_index,
                    analyzer_name=str(getattr(per_run_spec, "name", per_run_spec.key)),
                    analyzer_key=per_run_spec.key,
                    project_wide=True,
                )
            )
        per_run_result = run_per_run_analyzer(per_run_spec, cfg, report_detail=report_detail)
        if profiler is not None:
            profiler.emit(
                operation="checks",
                target_name=str(getattr(per_run_spec, "name", per_run_spec.key)),
                duration_ms=per_run_result.duration_ms or 0.0,
                success=per_run_result.status == "completed",
                payload={"analyzer_timings_ms": {per_run_result.key: per_run_result.duration_ms or 0.0}},
            )
        emit_line(f"\n=== {per_run_result.name} ({per_run_result.key}) ===")
        emit_analyzer_detail(per_run_result, report_detail, emit_line)
        yield ChecksTargetResult(
            target_name=str(getattr(per_run_spec, "name", per_run_spec.key)),
            is_library=False,
            analyzers=(per_run_result,),
            is_pseudo=True,
        )


#: Reserved report-cache entry that carries a target's parser-diagnostic counts.
#: The key space is the analyzer key space, so the reserved name is not a
#: selectable analyzer and can never collide with a real report.
_COMPLETENESS_ENTRY_KEY = "@target-completeness"


def _active_report_versions(enabled_analyzers: Iterable[AnalyzerSpec]) -> dict[str, str | None]:
    """Version markers for every active report family, including reserved entries.

    A report family absent from this mapping belongs to an analyzer that is no
    longer installed or enabled, so cache maintenance can remove its entries.
    """
    versions: dict[str, str | None] = {spec.key: getattr(spec, "version", None) for spec in enabled_analyzers}
    versions[_COMPLETENESS_ENTRY_KEY] = None
    versions[PRESENTATION_ENTRY_KEY] = None
    return versions


def active_report_versions(enabled_analyzers: Iterable[AnalyzerSpec]) -> dict[str, str | None]:
    """Version markers for every active report family, including reserved entries."""
    return _active_report_versions(enabled_analyzers)


@dataclass(frozen=True, slots=True)
class _TargetCompletenessRecord:
    """The parser-diagnostic counts one target's load produced.

    A warm run reports a target from its proven-current analyzer reports without
    loading the graph, so it cannot recount what the parser dropped. The counts
    ride beside those reports under their own key, which keeps a warm report as
    truthful as the cold run that produced it.
    """

    suppressed_diagnostics: dict[str, int]
    unavailable_libraries: tuple[str, ...]
    suppressed_diagnostic_details: tuple[SuppressedParserDiagnostic, ...] = ()


def _completeness_cache_key(
    report_cache_key: Callable[[str, str], str],
    project_key: str,
) -> str:
    return report_cache_key(project_key, _COMPLETENESS_ENTRY_KEY)


def _save_completeness_record(
    report_cache: AnalysisReportCache | None,
    *,
    report_cache_key: Callable[[str, str], str],
    graph: ProjectGraph,
    record: _TargetCompletenessRecord,
    snapshot: ManifestSnapshot | None = None,
) -> None:
    """Store one target's counts beside the reports they belong to, best effort."""
    if report_cache is None:
        return
    if not record.suppressed_diagnostics and not record.unavailable_libraries:
        # An empty record carries no information a consumer needs, and writing
        # it would pay a second manifest snapshot for every complete target.
        return
    metadata = report_cache_module.graph_analysis_cache_metadata(graph)
    if metadata is None:
        return
    project_key, manifest_files = metadata
    if snapshot is None:
        snapshot = graph.cache_provenance.analysis_manifest_snapshot
    key = _completeness_cache_key(report_cache_key, project_key)
    save_if_changed = getattr(report_cache, "save_if_changed", None)
    if callable(save_if_changed):
        if snapshot is None:
            save_if_changed(
                key,
                report=record,
                files=manifest_files,
                presented=True,
            )
        else:
            save_if_changed(
                key,
                report=record,
                files=manifest_files,
                presented=True,
                snapshot=snapshot,
            )
        return
    if snapshot is None:
        report_cache.save(
            key,
            report=record,
            files=manifest_files,
            presented=True,
        )
        return
    report_cache.save(
        key,
        report=record,
        files=manifest_files,
        presented=True,
        snapshot=snapshot,
    )


def _load_completeness_record(
    report_cache: AnalysisReportCache | None,
    *,
    report_cache_key: Callable[[str, str], str],
    project_key: str,
) -> _TargetCompletenessRecord | None:
    if report_cache is None:
        return None
    payload = report_cache.load(_completeness_cache_key(report_cache_key, project_key))
    payload_map = payload if as_object_mapping(payload) else None
    if payload_map is None:
        return None
    record = payload_map.get("report")
    return record if isinstance(record, _TargetCompletenessRecord) else None


class _CompletenessLog:
    """Collects what each target's load left unanalyzed, in target order."""

    def __init__(self) -> None:
        self._entries: dict[str, TargetCompleteness] = {}

    def record_loaded(self, target_name: str, graph: ProjectGraph) -> _TargetCompletenessRecord:
        # Every graph carries a typed LoadDiagnostics, including one restored
        # from an older pickle, so the fields are always present.
        diagnostics = graph.diagnostics
        suppressed = dict(diagnostics.suppressed_diagnostics)
        details = tuple(diagnostics.suppressed_diagnostic_details)
        unavailable = tuple(sorted(diagnostics.unavailable_libraries))
        self._entries[unit_key(target_name)] = TargetCompleteness(
            target_name=target_name,
            suppressed_diagnostics=dict(suppressed),
            unavailable_libraries=unavailable,
            suppressed_diagnostic_details=details,
        )
        return _TargetCompletenessRecord(
            suppressed_diagnostics=dict(suppressed),
            unavailable_libraries=unavailable,
            suppressed_diagnostic_details=details,
        )

    def record_from_cache(self, target_name: str, record: _TargetCompletenessRecord | None) -> None:
        self._entries[unit_key(target_name)] = TargetCompleteness(
            target_name=target_name,
            suppressed_diagnostics={} if record is None else dict(record.suppressed_diagnostics),
            unavailable_libraries=() if record is None else record.unavailable_libraries,
            from_cache=True,
            suppressed_diagnostic_details=() if record is None else record.suppressed_diagnostic_details,
        )

    def snapshot(self) -> tuple[TargetCompleteness, ...]:
        return tuple(self._entries.values())


def _iter_tracked_projects(
    projects: Iterator[LoadedProject],
    *,
    completeness: _CompletenessLog,
    report_cache: AnalysisReportCache | None,
    report_cache_key: Callable[[str, str], str],
) -> Iterator[LoadedProject]:
    """Record each target's load completeness, then let its graph go.

    The save runs after the consumer moved past the target, while this frame
    still holds the graph, so no graph outlives the target it was loaded for.
    """
    for target_name, project_bp, graph in projects:
        record = completeness.record_loaded(target_name, graph)
        target_snapshot = graph.cache_provenance.analysis_manifest_snapshot
        yield target_name, project_bp, graph
        _save_completeness_record(
            report_cache,
            report_cache_key=report_cache_key,
            graph=graph,
            record=record,
            snapshot=target_snapshot,
        )
        del project_bp, graph


def collect_run_checks_result(  # noqa: PLR0915 - the run keeps its phase state in one place
    cfg: ConfigDict,
    selected_keys: list[str] | None,
    *,
    use_cache: bool = True,
    refresh_ast: bool = False,
    persist_run: bool = False,
    build_module_tree: bool = False,
    project_path: str = "",
    iter_loaded_projects_fn: Callable[..., Iterator[LoadedProject]] | None = None,
    get_enabled_analyzers_fn: Callable[[], list[Any]] | None = None,
    target_is_library_fn: Callable[[ConfigDict, BasePicture, ProjectGraph], bool] | None = None,
    self_check_fn: Callable[[Mapping[str, object]], bool] | None = None,
    emit_output: Callable[[str], None] | None = None,
    progress: ProgressCallback | None = None,
    report_detail: ReportDetail = "full",
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
    cache_read_only: bool = False,
) -> ChecksRunResult:
    uses_default_loader = iter_loaded_projects_fn is None
    resolved_iter_loaded_projects = _iter_loaded_projects if uses_default_loader else iter_loaded_projects_fn
    resolved_enabled_analyzers = (
        checks_execution.get_enabled_analyzers if get_enabled_analyzers_fn is None else get_enabled_analyzers_fn
    )
    resolved_target_is_library = _target_is_library if target_is_library_fn is None else target_is_library_fn
    resolved_self_check = config_module.self_check if self_check_fn is None else self_check_fn
    resolved_get_cache_dir = get_cache_dir_or_none if get_cache_dir_fn is None else get_cache_dir_fn

    run_started_at = checks_records.utc_now_iso()
    output_lines: list[str] = []
    target_results: list[ChecksTargetResult] = []
    load_failures = LoadFailureLog()
    completeness_log = _CompletenessLog()

    def emit_line(message: object) -> None:
        text = str(message)
        output_lines.append(text)
        if emit_output is not None:
            emit_output(text)

    def load_projects(
        *, emit_output_fn: Callable[[str], None], progress_fn: ProgressCallback | None = None
    ) -> Iterator[LoadedProject]:
        if progress_fn is not None:
            if uses_default_loader and get_cache_dir_fn is not None:
                return resolved_iter_loaded_projects(
                    cfg,
                    refresh_ast=refresh_ast,
                    failure_sink=load_failures.record,
                    emit_output_fn=emit_output_fn,
                    progress_fn=progress_fn,
                    get_cache_dir_fn=get_cache_dir_fn,
                )
            return resolved_iter_loaded_projects(
                cfg,
                refresh_ast=refresh_ast,
                failure_sink=load_failures.record,
                emit_output_fn=emit_output_fn,
                progress_fn=progress_fn,
            )
        if uses_default_loader and get_cache_dir_fn is not None:
            return resolved_iter_loaded_projects(
                cfg,
                refresh_ast=refresh_ast,
                failure_sink=load_failures.record,
                emit_output_fn=emit_output_fn,
                get_cache_dir_fn=get_cache_dir_fn,
            )
        return resolved_iter_loaded_projects(
            cfg,
            refresh_ast=refresh_ast,
            failure_sink=load_failures.record,
            emit_output_fn=emit_output_fn,
        )

    analysis_settings = cfg.get("analysis")

    enabled_analyzers = list(cast(list[AnalyzerSpec], resolved_enabled_analyzers()))
    analyzers = list(
        cast(
            list[AnalyzerSpec],
            analysis_dispatch_module.get_cli_dispatch_analyzers(
                selected_keys=selected_keys,
                get_enabled_analyzers_fn=lambda: enabled_analyzers,
            ),
        )
    )
    selected_analyzer_keys = tuple(spec.key for spec in analyzers)

    # The report cache key reads each selected spec's declared version. A
    # pseudo-entry such as target completeness names no spec, so it keeps the
    # stable key it had before analyzer versions moved into the spec. Spec-like
    # test doubles may not declare a version, so a missing one reads as absent.
    # All enabled analyzers and reserved metadata entries stay in the active
    # map so cache maintenance only removes report families that became
    # unreachable.
    analyzer_versions = _active_report_versions(enabled_analyzers)

    def report_cache_key(project_key: str, analyzer_key: str) -> str:
        return compute_analysis_report_cache_key(
            project_key,
            analyzer_key,
            analyzer_version=analyzer_versions.get(analyzer_key),
            analysis_settings=analysis_settings,
        )

    if not analyzers:
        emit_line("❌ No matching checks found")
        return build_run_result(
            output_lines=output_lines,
            targets=(),
            selected_analyzers=selected_analyzer_keys,
            completeness=completeness_log.snapshot(),
        )

    per_target_analyzers, per_run_analyzers = partition_analyzers(analyzers)

    missing_targets = _missing_configured_targets(cfg) if per_target_analyzers else ()
    self_check_ok, self_check_lines = _run_self_check_preflight(
        _self_check_config(cfg, missing_targets),
        self_check_fn=resolved_self_check,
        selected_analyzers=selected_analyzer_keys,
    )
    if not self_check_ok:
        _emit_self_check_failure(self_check_lines, emit_line)
        return build_run_result(
            output_lines=output_lines,
            targets=(),
            selected_analyzers=selected_analyzer_keys,
            completeness=completeness_log.snapshot(),
        )

    emit_line("\n--- Running checks ---")
    flush_stdout()
    target_names = project_application.get_analyzed_targets(cfg) if per_target_analyzers else []
    target_total = len(target_names)
    if progress is not None:
        progress(
            AnalysisProgressEvent(
                phase=ProgressPhase.START,
                target_total=target_total,
                analyzer_total=len(per_target_analyzers),
                project_wide_total=len(per_run_analyzers),
            )
        )
    # A per-run-only selection uses no stored analyzer report, but constructing
    # the report cache still prunes entries left by analyzers that are no longer
    # active.
    report_cache = report_cache_module.create_analysis_report_cache(
        cfg,
        use_cache=use_cache,
        debug_enabled_fn=debug_enabled,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=resolved_get_cache_dir,
        analyzer_versions=analyzer_versions,
    )
    # The per-unit result cache follows the same use_cache gate: --no-cache
    # disables both the report cache and the unit result cache.
    unit_result_cache: UnitResultCache | None = None
    if use_cache:
        cache_dir = resolved_get_cache_dir() if resolved_get_cache_dir is not None else get_cache_dir_or_none()
        if cache_dir is not None:
            # Read-only mode activates via the explicit flag, the analysis
            # config, or automatically when the cache directory is not
            # writable. A read-only cache still serves hits; it just never
            # writes, evicts, or creates a signing key.
            effective_read_only = cache_read_only or _cache_read_only_from_config(cfg)
            if not effective_read_only:
                effective_read_only = not cache_dir_is_writable(cache_dir)
            max_size_bytes, max_age_seconds = _unit_result_cache_bounds_from_config(cfg)
            unit_result_cache = build_unit_result_cache(
                cache_dir,
                read_only=effective_read_only,
                max_size_bytes=max_size_bytes,
                max_age_seconds=max_age_seconds,
            )
    profiler = profiling_module.create_profiler()
    # A per-run-only selection has no per-target analyzer, so loading the
    # project would pay the full parse cost for nothing.
    projects: Iterator[LoadedProject]
    if per_target_analyzers and progress is not None:
        projects = load_projects(emit_output_fn=emit_line, progress_fn=progress)
    elif per_target_analyzers:
        projects = load_projects(emit_output_fn=emit_line)
    else:
        projects = iter(())
    loaded_projects = _iter_tracked_projects(
        projects,
        completeness=completeness_log,
        report_cache=report_cache,
        report_cache_key=report_cache_key,
    )
    execution = TargetExecution(
        cfg=cfg,
        analyzers=tuple(analyzers),
        per_target_analyzers=tuple(per_target_analyzers),
        report_cache=report_cache,
        report_cache_key=report_cache_key,
        profiler=profiler,
        target_is_library_fn=resolved_target_is_library,
        emit_line=emit_line,
        build_module_tree=build_module_tree,
        progress=progress,
        report_detail=report_detail,
        unit_result_cache=unit_result_cache,
    )
    try:
        with project_loading_module.parser_discovery_session(
            cfg,
            targets=target_names,
            get_cache_dir_fn=resolved_get_cache_dir,
        ):
            # A target whose selected analyzers all have a proven-current report
            # is reported from the cache. Its parser session is shared with the
            # targets that still have to load, so one discovery scan serves the
            # whole run.
            probes = checks_execution.probe_cached_targets(
                cfg,
                target_names,
                execution=execution,
                project_cache_key_fn=project_application.cache_key_for_target,
                refresh_ast=refresh_ast,
                get_cache_dir_fn=resolved_get_cache_dir,
            )
            for probe_name in probes:
                # A cached target's graph is never loaded, so its counts come
                # from the entry the cold run stored beside those reports.
                probe = probes[probe_name]
                completeness_log.record_from_cache(
                    probe_name,
                    _load_completeness_record(
                        report_cache,
                        report_cache_key=report_cache_key,
                        project_key=probe.project_key or project_application.cache_key_for_target(cfg, probe_name),
                    ),
                )
            with project_loading_module.parser_discovery_session(
                cfg,
                targets=target_names,
                skip_targets=tuple(probes),
                get_cache_dir_fn=resolved_get_cache_dir,
            ):
                for completed_targets, outcome in enumerate(
                    checks_execution.iter_target_outcomes(
                        target_names,
                        loaded_projects,
                        execution=execution,
                        cached=probes,
                    ),
                    start=1,
                ):
                    target_results.append(outcome.target)
                    if progress is not None and not outcome.cancelled:
                        progress(
                            AnalysisProgressEvent(
                                phase=ProgressPhase.TARGET_COMPLETE,
                                target_total=target_total,
                                analyzer_total=len(per_target_analyzers),
                                project_wide_total=len(per_run_analyzers),
                                target_index=completed_targets,
                                target_name=outcome.target.target_name,
                            )
                        )
                    if outcome.cancelled:
                        return build_run_result(
                            output_lines=output_lines,
                            targets=target_results,
                            selected_analyzers=selected_analyzer_keys,
                            cancelled=True,
                            failures=load_failures.snapshot(),
                            completeness=completeness_log.snapshot(),
                        )
        for per_run_result in _iter_per_run_analyzer_results(
            per_run_analyzers,
            cfg,
            emit_line,
            profiler=profiler,
            progress=progress,
            report_detail=report_detail,
        ):
            target_results.append(per_run_result)
    except KeyboardInterrupt:
        return build_run_result(
            output_lines=output_lines,
            targets=target_results,
            selected_analyzers=selected_analyzer_keys,
            cancelled=True,
            failures=load_failures.snapshot(),
            completeness=completeness_log.snapshot(),
        )

    result = build_run_result(
        output_lines=output_lines,
        targets=target_results,
        selected_analyzers=selected_analyzer_keys,
        failures=load_failures.snapshot(),
        completeness=completeness_log.snapshot(),
    )
    if persist_run:
        # ``persist_run_result`` keeps a cancelled run or a run with unloaded
        # targets out of history; that rule lives in one place.
        stored = checks_records.persist_run_result(
            result,
            cfg,
            started_at=run_started_at,
            project_path=project_path,
        )
        if stored is not None:
            result = replace(result, run_id=stored.run_id, stored_record=stored)
    return result


def run_checks_result(
    cfg: ConfigDict,
    selected_keys: list[str] | None,
    *,
    use_cache: bool = True,
    refresh_ast: bool = False,
    persist_run: bool = True,
    build_module_tree: bool = False,
    project_path: str = "",
    iter_loaded_projects_fn: Callable[..., Iterator[LoadedProject]] | None = None,
    get_enabled_analyzers_fn: Callable[[], list[Any]] | None = None,
    target_is_library_fn: Callable[[ConfigDict, BasePicture, ProjectGraph], bool] | None = None,
    self_check_fn: Callable[[Mapping[str, object]], bool] | None = None,
    emit_output: Callable[[str], None] | None = None,
    report_detail: ReportDetail = "full",
    cache_read_only: bool = False,
) -> ChecksRunResult:
    emit = output_module.emit_output if emit_output is None else emit_output
    return collect_run_checks_result(
        cfg,
        selected_keys,
        use_cache=use_cache,
        refresh_ast=refresh_ast,
        persist_run=persist_run,
        build_module_tree=build_module_tree,
        project_path=project_path,
        iter_loaded_projects_fn=iter_loaded_projects_fn,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        target_is_library_fn=target_is_library_fn,
        self_check_fn=self_check_fn,
        emit_output=emit,
        report_detail=report_detail,
        cache_read_only=cache_read_only,
    )


def run_checks(
    cfg: ConfigDict,
    selected_keys: list[str] | None,
    *,
    use_cache: bool = True,
    refresh_ast: bool = False,
    build_module_tree: bool = False,
    project_path: str = "",
    iter_loaded_projects_fn: Callable[..., Iterator[LoadedProject]] | None = None,
    get_enabled_analyzers_fn: Callable[[], list[Any]] | None = None,
    target_is_library_fn: Callable[[ConfigDict, BasePicture, ProjectGraph], bool] | None = None,
    pause_fn: Callable[[], None] | None = None,
    self_check_fn: Callable[[Mapping[str, object]], bool] | None = None,
    emit_output: Callable[[str], None] | None = None,
    report_detail: ReportDetail = "full",
) -> None:
    result = run_checks_result(
        cfg,
        selected_keys,
        use_cache=use_cache,
        refresh_ast=refresh_ast,
        persist_run=True,
        build_module_tree=build_module_tree,
        project_path=project_path,
        iter_loaded_projects_fn=iter_loaded_projects_fn,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        target_is_library_fn=target_is_library_fn,
        self_check_fn=self_check_fn,
        emit_output=emit_output,
        report_detail=report_detail,
    )
    if result.cancelled:
        output_module.handle_analysis_cancellation(pause_fn=pause_fn)
        return
    if pause_fn is not None:
        pause_fn()
