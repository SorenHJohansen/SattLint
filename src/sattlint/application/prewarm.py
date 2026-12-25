"""Non-blocking analysis report cache probing and prewarm for interactive open.

The probe checks only stored analyzer reports and file proofs; it never loads a
parser project. A stale or missing report cache is then filled by a normal
cached analysis run without storing run history, so a later warm open reports
from cache without loading any target.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .. import cache as cache_module
from ..analyzers import registry as analyzer_registry_module
from ..analyzers.framework import AnalyzerSpec
from ..config.types import ConfigDict
from ..core import profiling as profiling_module
from ..core.debug import debug_enabled
from ..project import cache as report_cache_module
from ..project import loading as project_loading_module
from . import checks as checks_module
from . import checks_execution
from . import project as project_application
from .cancellation import AnalysisCancellation

__all__ = [
    "ReportCacheState",
    "prewarm_project_reports",
    "prewarm_project_reports_in_subprocess",
    "probe_project_reports_current",
    "project_reports_are_current",
    "report_cache_needs_prewarm",
]


@dataclass(frozen=True, slots=True)
class ReportCacheState:
    """Whether every selected per-target report is proven current.

    ``cache_available`` is false when the report cache is disabled (debug
    mode), cannot be created, or no selected analyzer can be resolved. Such a
    target cannot be prewarmed and must not start background analysis.
    """

    current: bool
    cache_available: bool = True
    target_names: tuple[str, ...] = ()
    missing_targets: tuple[str, ...] = ()


type _EnabledAnalyzersFn = Callable[[], Sequence[AnalyzerSpec]]
type _CacheDirFn = Callable[[], Path | None]


def _discard_output(_message: str) -> None:
    return None


def _enabled_analyzers_fn(value: _EnabledAnalyzersFn | None) -> _EnabledAnalyzersFn:
    return checks_execution.get_enabled_analyzers if value is None else value


def _cache_dir_fn(value: _CacheDirFn | None) -> _CacheDirFn:
    return cache_module.get_cache_dir_or_none if value is None else value


def _selected_specs(
    selected_keys: Sequence[str],
    get_enabled_analyzers_fn: _EnabledAnalyzersFn,
) -> list[AnalyzerSpec]:
    if not selected_keys:
        return []
    return list(
        analyzer_registry_module.get_cli_dispatch_analyzers(
            selected_keys=selected_keys,
            get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        )
    )


def _prewarm_keys(
    selected_keys: Sequence[str],
    get_enabled_analyzers_fn: _EnabledAnalyzersFn,
) -> list[str]:
    """The selected per-target analyzer keys a prewarm run persists reports for.

    Per-run analyzers such as ICF have no per-target report cache entry and are
    never part of prewarm, even when selected for a normal analysis run.
    """
    enabled_analyzers = list(get_enabled_analyzers_fn())
    specs = _selected_specs(selected_keys, lambda: enabled_analyzers)
    per_target, _per_run = checks_execution.partition_analyzers(specs)
    return [spec.key for spec in per_target]


def _unavailable_state(target_names: tuple[str, ...]) -> ReportCacheState:
    return ReportCacheState(
        current=False,
        cache_available=False,
        target_names=target_names,
        missing_targets=target_names,
    )


def probe_project_reports_current(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    get_enabled_analyzers_fn: _EnabledAnalyzersFn | None = None,
    get_cache_dir_fn: _CacheDirFn | None = None,
) -> ReportCacheState:
    """Prove selected per-target analyzer reports current without loading a project."""
    enabled_fn = _enabled_analyzers_fn(get_enabled_analyzers_fn)
    cache_dir_fn = _cache_dir_fn(get_cache_dir_fn)
    target_names = tuple(project_application.get_analyzed_targets(cfg))
    if not selected_keys:
        return ReportCacheState(current=True, target_names=target_names)
    enabled_analyzers = list(enabled_fn())
    analyzers = _selected_specs(selected_keys, lambda: enabled_analyzers)
    if not analyzers:
        return _unavailable_state(target_names)
    per_target_analyzers, _per_run_analyzers = checks_execution.partition_analyzers(analyzers)
    if not per_target_analyzers or not target_names:
        return ReportCacheState(current=True, target_names=target_names)
    if debug_enabled(cfg):
        return _unavailable_state(target_names)
    cache_dir = cache_dir_fn()
    if cache_dir is None:
        return _unavailable_state(target_names)

    analyzer_versions = checks_module.active_report_versions(enabled_analyzers)
    analysis_settings = cfg.get("analysis")

    def report_cache_key(project_key: str, analyzer_key: str) -> str:
        return cache_module.compute_analysis_report_cache_key(
            project_key,
            analyzer_key,
            analyzer_version=analyzer_versions.get(analyzer_key),
            analysis_settings=analysis_settings,
        )

    report_cache = report_cache_module.create_analysis_report_cache(
        cfg,
        use_cache=True,
        debug_enabled_fn=debug_enabled,
        analysis_report_cache_cls=cache_module.AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
        analyzer_versions=analyzer_versions,
    )
    if report_cache is None:
        return _unavailable_state(target_names)
    execution = checks_execution.TargetExecution(
        cfg=cfg,
        analyzers=tuple(analyzers),
        per_target_analyzers=tuple(per_target_analyzers),
        report_cache=report_cache,
        report_cache_key=report_cache_key,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=project_application.target_is_library,
        emit_line=lambda _message: None,
        build_module_tree=False,
        progress=None,
        report_detail="none",
    )
    with project_loading_module.parser_discovery_session(
        cfg,
        targets=target_names,
        get_cache_dir_fn=lambda: cache_dir,
    ):
        probes = checks_execution.probe_cached_targets(
            cfg,
            target_names,
            execution=execution,
            project_cache_key_fn=project_application.cache_key_for_target,
            get_cache_dir_fn=lambda: cache_dir,
        )
    missing = tuple(name for name in target_names if name not in probes)
    return ReportCacheState(
        current=not missing,
        cache_available=True,
        target_names=target_names,
        missing_targets=missing,
    )


def project_reports_are_current(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    get_enabled_analyzers_fn: _EnabledAnalyzersFn | None = None,
    get_cache_dir_fn: _CacheDirFn | None = None,
) -> bool:
    """Whether the selected analyzer reports are already proven current."""
    return probe_project_reports_current(
        cfg,
        selected_keys,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        get_cache_dir_fn=get_cache_dir_fn,
    ).current


def report_cache_needs_prewarm(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    get_enabled_analyzers_fn: _EnabledAnalyzersFn | None = None,
    get_cache_dir_fn: _CacheDirFn | None = None,
) -> bool:
    """Whether background prewarm can populate a missing or stale report cache."""
    state = probe_project_reports_current(
        cfg,
        selected_keys,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        get_cache_dir_fn=get_cache_dir_fn,
    )
    return state.cache_available and not state.current


def _verify_prewarm(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    get_enabled_analyzers_fn: _EnabledAnalyzersFn,
    get_cache_dir_fn: _CacheDirFn,
) -> bool:
    after = probe_project_reports_current(
        cfg,
        selected_keys,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        get_cache_dir_fn=get_cache_dir_fn,
    )
    return after.cache_available and after.current


def prewarm_project_reports(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    emit_output_fn: Callable[[str], None] | None = None,
    get_enabled_analyzers_fn: _EnabledAnalyzersFn | None = None,
    get_cache_dir_fn: _CacheDirFn | None = None,
) -> bool:
    """Populate missing or stale analyzer reports in the current process.

    Returns ``True`` only when usable report-cache entries for every target are
    proven current afterwards. A current cache returns immediately without
    loading a parser project or emitting output; an unavailable cache or a run
    that persists nothing also returns ``False`` without background work.
    """
    enabled_fn = _enabled_analyzers_fn(get_enabled_analyzers_fn)
    cache_dir_fn = _cache_dir_fn(get_cache_dir_fn)
    state = probe_project_reports_current(
        cfg,
        selected_keys,
        get_enabled_analyzers_fn=enabled_fn,
        get_cache_dir_fn=cache_dir_fn,
    )
    if state.current:
        return True
    if not state.cache_available:
        return False
    emit: Callable[[str], None] = _discard_output if emit_output_fn is None else emit_output_fn
    emit(f"Prewarming analysis reports for {len(state.target_names)} target(s)...")
    prewarm_keys = _prewarm_keys(selected_keys, enabled_fn)
    result = checks_module.collect_run_checks_result(
        cfg,
        prewarm_keys,
        use_cache=True,
        refresh_ast=False,
        persist_run=False,
        build_module_tree=False,
        project_path="",
        get_enabled_analyzers_fn=lambda: list(enabled_fn()),
        target_is_library_fn=project_application.target_is_library,
        emit_output=emit,
        progress=None,
        report_detail="none",
        get_cache_dir_fn=cache_dir_fn,
    )
    if result.failures or result.analyzer_failures or result.cancelled or not result.targets:
        return False
    return _verify_prewarm(
        cfg,
        selected_keys,
        get_enabled_analyzers_fn=enabled_fn,
        get_cache_dir_fn=cache_dir_fn,
    )


def prewarm_project_reports_in_subprocess(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    emit_output_fn: Callable[[str], None] | None = None,
    cancellation: AnalysisCancellation | None = None,
) -> bool:
    """Populate stale reports in a child process and return whether they are current."""
    from . import subprocess_analysis  # noqa: PLC0415

    return subprocess_analysis.run_prewarm_in_subprocess(
        cfg,
        selected_keys,
        emit_output_fn=emit_output_fn,
        cancellation=cancellation,
    )
