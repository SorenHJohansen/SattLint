# pyright: reportUnusedFunction=false
"""Project and target orchestration for the application layer.

Direct replacement for the old flat ``app_analysis`` + ``_app_facade_project``
helpers: these functions bind the owning implementations (:mod:`sattlint.project.loading`,
:mod:`sattlint.project.support`, :mod:`sattlint.cache`,
:mod:`sattlint.console`) to the application defaults, so external callers get the
same behaviour the interactive TUI used to depend on (in particular
``TargetLoadError`` on load failures).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

from sattlint.parser_api import BasePicture, LoadValidation

from .. import cache as cache_module
from .. import console as console_module
from ..config.types import ConfigDict
from ..core.progress import ProgressCallback
from ..models.project_graph import ProjectGraph
from ..project import cache_diagnostics as cache_diagnostics_module
from ..project import loading as analysis_loading_module
from ..project import support as support_module
from ..project.loading import is_within_directory
from ..project.support import LoadFailureDetail
from ..utils.casefolding import unit_equal, unit_key

AnalysisReportCache = cache_module.AnalysisReportCache
get_cache_dir: Callable[[], Path | None] = cache_module.get_cache_dir_or_none
LoadedProject = tuple[str, BasePicture, ProjectGraph]


def _get_analyzed_targets(cfg: ConfigDict) -> list[str]:
    """The configured targets, after case-insensitive de-duplication."""
    return support_module.get_analyzed_targets(cfg)


get_analyzed_targets = _get_analyzed_targets


def _require_analyzed_targets(cfg: ConfigDict) -> list[str]:
    return support_module.require_analyzed_targets(cfg)


def _cache_key_for_target(cfg: ConfigDict, target_name: str) -> str:
    return support_module.cache_key_for_target(
        cfg,
        target_name,
        compute_cache_key_fn=cache_module.compute_cache_key,
    )


cache_key_for_target = _cache_key_for_target


def _target_validation_warnings(target_name: str, warnings: list[str]) -> list[str]:
    return support_module.target_validation_warnings(target_name, warnings)


target_validation_warnings = _target_validation_warnings


def _print_validation_warnings(warnings: list[str], *, limit: int = 12) -> None:
    support_module.print_validation_warnings(warnings, print_fn=emit_output, limit=limit)


print_validation_warnings = _print_validation_warnings


def _source_paths_for_current_target(project_bp: BasePicture, graph: ProjectGraph) -> set[Path]:
    return analysis_loading_module.source_paths_for_current_target(
        project_bp,
        graph,
        unit_equal_fn=unit_equal,
        unit_key_fn=unit_key,
    )


source_paths_for_current_target = _source_paths_for_current_target


def _target_is_library(cfg: ConfigDict, project_bp: BasePicture, graph: ProjectGraph) -> bool:
    return analysis_loading_module.target_is_library(
        cfg,
        project_bp,
        graph,
        source_paths_for_current_target_fn=_source_paths_for_current_target,
        is_within_directory_fn=is_within_directory,
    )


target_is_library = _target_is_library


def _iter_loaded_projects(
    cfg: ConfigDict,
    *,
    refresh_ast: bool = False,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]] = _require_analyzed_targets,
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]] | None = None,
    failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
    emit_output_fn: Callable[..., None] | None = None,
    progress_fn: ProgressCallback | None = None,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> Iterator[LoadedProject]:
    resolved_emit_output = emit_output if emit_output_fn is None else emit_output_fn
    resolved_get_cache_dir = get_cache_dir if get_cache_dir_fn is None else get_cache_dir_fn
    if load_project_fn is None and progress_fn is None:
        return analysis_loading_module.iter_loaded_projects_batch(
            cfg,
            refresh_ast=refresh_ast,
            require_analyzed_targets_fn=require_analyzed_targets_fn,
            load_project_fn=load_project,
            emit_output_fn=resolved_emit_output,
            failure_sink=failure_sink,
            get_cache_dir_fn=resolved_get_cache_dir,
        )
    return analysis_loading_module.iter_loaded_projects(
        cfg,
        refresh_ast=refresh_ast,
        require_analyzed_targets_fn=require_analyzed_targets_fn,
        load_project_fn=load_project if load_project_fn is None else load_project_fn,
        emit_output_fn=resolved_emit_output,
        failure_sink=failure_sink,
        progress_fn=progress_fn,
        get_cache_dir_fn=resolved_get_cache_dir,
    )


iter_loaded_projects = _iter_loaded_projects


def load_project(
    cfg: ConfigDict,
    target_name: str | None = None,
    *,
    refresh_ast: bool = False,
    collect_stage_timings: bool = False,
    load_graphics: bool = True,
    load_distribution: bool = False,
    validate: LoadValidation | None = None,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]] = _require_analyzed_targets,
    cache_key_for_target_fn: Callable[[ConfigDict, str], str] = _cache_key_for_target,
    target_load_error_factory: Callable[..., Exception] | None = support_module.TargetLoadError,
    get_cache_dir_fn: Callable[[], Path | None] = get_cache_dir,
    status_update_fn: Callable[[str], None] | None = None,
    live_status: bool = True,
) -> tuple[BasePicture, ProjectGraph]:
    # ``refresh_ast`` stays on the facade for the CLI/inspect callers. The
    # parser validates its own per-file AST cache against the source bytes on
    # every load, so no SattLint graph cache is bypassed or refreshed here.
    del refresh_ast
    if status_update_fn is not None or not live_status or not console_module.live_status_enabled():
        return analysis_loading_module.load_project(
            cfg,
            target_name=target_name,
            collect_stage_timings=collect_stage_timings,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
            validate=validate,
            require_analyzed_targets_fn=require_analyzed_targets_fn,
            cache_key_for_target_fn=cache_key_for_target_fn,
            target_load_error_factory=target_load_error_factory,
            get_cache_dir_fn=get_cache_dir_fn,
            status_update_fn=status_update_fn,
        )
    return analysis_loading_module.load_project_with_live_status(
        cfg,
        target_name=target_name,
        collect_stage_timings=collect_stage_timings,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
        validate=validate,
        require_analyzed_targets_fn=require_analyzed_targets_fn,
        cache_key_for_target_fn=cache_key_for_target_fn,
        target_load_error_factory=target_load_error_factory,
        get_cache_dir_fn=get_cache_dir_fn,
        live_status_line_factory=console_module.live_status_line,
    )


def load_program_ast(
    cfg: ConfigDict,
    program_name: str,
) -> tuple[BasePicture, ProjectGraph]:
    if not console_module.live_status_enabled():
        return analysis_loading_module.load_program_ast(cfg, program_name)
    return analysis_loading_module.load_program_ast_with_live_status(
        cfg,
        program_name,
        live_status_line_factory=console_module.live_status_line,
    )


def refresh_ast_cache(
    cfg: ConfigDict,
    *,
    get_analyzed_targets_fn: Callable[[ConfigDict], list[str]] = _get_analyzed_targets,
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]] = load_project,
    get_cache_dir_fn: Callable[[], Path | None] = get_cache_dir,
    emit_output_fn: Callable[..., None] | None = None,
) -> bool:
    """Explicitly load every target through the parser AST cache."""
    resolved_emit_output_fn = emit_output if emit_output_fn is None else emit_output_fn
    return analysis_loading_module.refresh_ast_cache(
        cfg,
        get_analyzed_targets_fn=get_analyzed_targets_fn,
        load_project_fn=load_project_fn,
        get_cache_dir_fn=get_cache_dir_fn,
        emit_output_fn=resolved_emit_output_fn,
    )


def parser_cache_status(
    cfg: ConfigDict,
    *,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> cache_diagnostics_module.ParserCacheStatus:
    """Report parser cache availability and identity without loading a project."""
    return cache_diagnostics_module.parser_cache_status(cfg, get_cache_dir_fn=get_cache_dir_fn)


def startup_cache_diagnostics(
    cfg: ConfigDict,
    *,
    refresh_ast_ran: bool = False,
    counters: cache_diagnostics_module.CounterSnapshot | None = None,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> cache_diagnostics_module.StartupCacheDiagnostics:
    """Report startup cache state and the counters from the opening operation."""
    return cache_diagnostics_module.startup_cache_diagnostics(
        cfg,
        refresh_ast_ran=refresh_ast_ran,
        counters=counters,
        get_cache_dir_fn=get_cache_dir_fn,
    )


emit_output: Callable[..., None] = console_module.print_output  # type: ignore[assignment]
