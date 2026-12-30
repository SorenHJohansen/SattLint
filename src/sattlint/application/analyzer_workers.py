"""Run per-target analyzers in the parent process, in the run's declared order.

Every per-target analyzer reads the same loaded project graph and the same
analysis context. An analyzer is pure Python and holds the GIL for its whole
run, so only one can make progress at a time. A process pool measured slower
than this loop on every benchmark fixture, because each worker paid for setup
the parent had already done, so there is no pooled path.

Analyzers may read each other's shared artifacts as an optional memoization
(the ``variables`` collector publishes views for derived analyzers). The
``variables``, ``datatype-fields``, and ``same-cycle`` analyzers stay in one
group and run in producer order with ``variables`` first, so later passes reuse
the published foundation and dependency facts instead of repeating the variable
traversal.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import cast

from sattlint.parser_api import BasePicture

from ..analyzers import registry as analysis_dispatch_module
from ..analyzers.framework import (
    AnalysisContext,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
)
from ..analyzers.shared.instance_paths import rewrite_typedef_paths
from ..cache import AnalysisReportCache, UnitResultCache, compute_unit_result_cache_key
from ..config.types import ConfigDict
from ..core import profiling as profiling_module
from ..core.debug import debug_enabled
from ..core.timings import PhaseTiming
from ..models.project_graph import ProjectGraph
from ..parser_api import SnapshotAdapter, SnapshotProofState
from ..project import cache as report_cache_module
from ..reporting.target_report import normalize_report_target_name
from .checks_results import ChecksAnalyzerResult, ReportDetail
from .findings import extract_report_findings

__all__ = [
    "SEQUENTIAL_GROUPS",
    "AnalyzerJobResult",
    "AnalyzerRun",
    "analyze_job",
    "analyzer_failure_message",
    "analyzer_jobs",
    "degraded_job_result",
]

#: Analyzers that share work run next to each other, in the listed order.
#:
#: ``variables`` publishes the collected views that ``datatype-fields`` and
#: ``same-cycle`` consume, so separating them repeats the whole variable
#: traversal or dependency contract lookups. Run together, the later passes
#: reuse the published dependency facts and foundation.
SEQUENTIAL_GROUPS: tuple[tuple[str, ...], ...] = (("variables", "datatype-fields", "same-cycle"),)


def analyzer_jobs(analyzer_keys: Sequence[str]) -> tuple[tuple[str, ...], ...]:
    """Group the selected analyzer keys into the jobs the run executes.

    A group is used only when at least two of its members are selected, and its
    members run in the group's declared dependency order so producers stay
    ahead of consumers. Everything else is one analyzer per job.
    """
    selected_keys = set(analyzer_keys)
    grouped: dict[str, tuple[str, ...]] = {}
    for group in SEQUENTIAL_GROUPS:
        members = tuple(key for key in group if key in selected_keys)
        if len(members) > 1:
            for key in members:
                grouped[key] = members
    jobs: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for key in analyzer_keys:
        if key in seen:
            continue
        members = grouped.get(key, (key,))
        jobs.append(members)
        seen.update(members)
    return tuple(jobs)


@dataclass(frozen=True, slots=True)
class AnalyzerRun:
    """Everything one per-target analyzer needs, prepared before the loop."""

    cfg: ConfigDict
    target_name: str
    context: AnalysisContext
    graph: ProjectGraph
    report_cache: AnalysisReportCache | None
    report_cache_key: Callable[[str, str], str]
    specs: Mapping[str, AnalyzerSpec]
    report_detail: ReportDetail = "full"
    #: Shared per-target snapshot proof so each analyzer does not re-hash the
    #: same file manifest before running.
    snapshot_cache: report_cache_module.ManifestSnapshotCache | None = None
    #: Per-unit result cache for analyzers that declare per-unit granularity.
    #: ``None`` when ``--no-cache`` is active or the cache is unusable.
    unit_result_cache: UnitResultCache | None = None


@dataclass(frozen=True, slots=True)
class AnalyzerJobResult:
    """One analyzer's finished result."""

    key: str
    result: ChecksAnalyzerResult
    phase_timings_ms: tuple[PhaseTiming, ...] = ()


def analyzer_failure_message(name: str, exc: BaseException, *, debug: bool) -> str:
    """Describe a failed analyzer without putting internals in shared output.

    The exception text can carry internal paths, values, and local names, and the
    summary reaches run history, CI logs, and the UI. In a normal run the message
    names the exception type only; ``debug`` keeps the full text for the person
    diagnosing the failure.
    """
    if debug:
        return f"{name} failed: {exc}"
    return f"{name} failed: {type(exc).__name__}"


def _rewrite_typedef_issue_paths(report: object, base_picture: BasePicture) -> None:
    for attr in ("issues", "hits"):
        items = getattr(report, attr, None)
        if isinstance(items, list):
            setattr(report, attr, rewrite_typedef_paths(cast(list[object], items), base_picture))


def _unit_cache_coordinates(
    run: AnalyzerRun,
    spec: AnalyzerSpec,
) -> tuple[str, str, str] | None:
    """Compute ``(unit_key, unit_snapshot_digest, entry_digest)`` for per-unit caching.

    Returns ``None`` when per-unit caching does not apply: the feature is not
    enabled (``SATTLINT_UNIT_RESULT_CACHE``), the analyzer has not been
    migrated (empty ``result_cache_version``), does not declare per-unit
    granularity, its scope is PROJECT, the parser project has no proven
    snapshot revision, or the referenced boundary has missing or untrusted
    definitions (fail closed: never serve a stale result).
    """

    # The per-unit result cache is opt-in for the vertical slice. Set
    # SATTLINT_UNIT_RESULT_CACHE=1 to enable it.
    if os.environ.get("SATTLINT_UNIT_RESULT_CACHE", "").strip().casefold() not in {"1", "true", "yes", "on"}:
        return None
    # Use getattr with defaults so test mocks and older plugin specs that
    # predate the cache metadata fields are treated as not cacheable.
    result_cache_version = getattr(spec, "result_cache_version", "")
    if not result_cache_version:
        return None
    output_granularity = getattr(spec, "output_granularity", AnalyzerOutputGranularity.PER_TARGET)
    input_scope = getattr(spec, "input_scope", AnalyzerInputScope.PROJECT)
    if output_granularity != AnalyzerOutputGranularity.PER_UNIT:
        return None
    if input_scope == AnalyzerInputScope.PROJECT:
        return None

    project = run.graph.project
    revision = project.snapshot_revision
    if revision is None or revision.proof_state != SnapshotProofState.PROVEN:
        return None

    try:
        adapter = SnapshotAdapter(project)
        unit_name = run.graph.program_name_for(run.context.base_picture)
        unit_snapshot = adapter.unit_snapshot_key(unit_name)
        boundary = adapter.referenced_boundary(unit_name)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        return None

    if boundary.missing_definition_keys or boundary.untrusted_definition_keys:
        return None

    entry_digest = compute_unit_result_cache_key(
        spec,
        unit_snapshot_digest=unit_snapshot.digest,
        referenced_boundary_digest=boundary.sha256,
    )
    return (unit_name, unit_snapshot.digest, entry_digest)


def analyze_job(run: AnalyzerRun, key: str) -> AnalyzerJobResult:
    """Run one analyzer and normalize its report into a result record.

    Raises whatever the analyzer raises; the caller decides whether that becomes
    a failure record (``degraded_job_result``) or a cancellation.
    """
    spec = run.specs[key]
    started_at = perf_counter()
    presented_cache_hit = False

    # Per-unit result cache: skip the analyzer entirely when a proven-current
    # entry exists for this unit.
    if run.unit_result_cache is not None:
        coords = _unit_cache_coordinates(run, spec)
        if coords is not None:
            unit_key, unit_snapshot_digest, entry_digest = coords
            cached = run.unit_result_cache.load(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=unit_snapshot_digest,
                entry_digest=entry_digest,
            )
            if cached is not None:
                findings = tuple(cf.to_finding() for cf in cached.findings)
                duration_ms = round((perf_counter() - started_at) * 1000, 3)
                return AnalyzerJobResult(
                    key=key,
                    result=ChecksAnalyzerResult(
                        key=spec.key,
                        name=str(spec.name),
                        status="completed",
                        summary=None,
                        report_kind="UnitResultCache",
                        issue_count=len(findings),
                        findings=findings,
                        duration_ms=duration_ms,
                        phase_timings_ms=(),
                    ),
                    phase_timings_ms=(),
                )

    def _record_presented_cache_hit(presented: bool) -> None:
        nonlocal presented_cache_hit
        presented_cache_hit = presented

    report = report_cache_module.run_with_analysis_report_cache(
        run.graph,
        report_cache=run.report_cache,
        analyzer_cache_key=spec.key,
        run_fn=lambda: analysis_dispatch_module.run_registry_analyzer(spec, run.context),
        compute_analysis_report_cache_key_fn=run.report_cache_key,
        snapshot_cache=run.snapshot_cache,
        on_cache_hit=_record_presented_cache_hit,
    )
    duration_ms = round((perf_counter() - started_at) * 1000, 3)

    # A presented cache hit already stores the instance-path rewrite. Legacy
    # entries and fresh reports still need the local rewrite.
    if not presented_cache_hit:
        _rewrite_typedef_issue_paths(report, run.context.base_picture)
    phase_timings_ms = profiling_module.normalize_phase_timings_ms(getattr(report, "phase_timings", None))
    report = normalize_report_target_name(report, run.target_name)
    summary_text = report.summary() if run.report_detail == "full" else None
    findings = extract_report_findings(report, default_name=run.target_name)

    # Save to the per-unit result cache for future warm runs.
    if run.unit_result_cache is not None:
        coords = _unit_cache_coordinates(run, spec)
        if coords is not None:
            unit_key, unit_snapshot_digest, entry_digest = coords
            run.unit_result_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=unit_snapshot_digest,
                entry_digest=entry_digest,
                findings=findings,
            )

    return AnalyzerJobResult(
        key=key,
        result=ChecksAnalyzerResult(
            key=spec.key,
            name=str(spec.name),
            status="completed",
            summary=summary_text,
            report_kind=type(report).__name__,
            issue_count=len(findings),
            findings=findings,
            duration_ms=duration_ms,
            phase_timings_ms=phase_timings_ms,
        ),
        phase_timings_ms=phase_timings_ms,
    )


def _failed_job_result(run: AnalyzerRun, key: str, summary: str) -> AnalyzerJobResult:
    spec = run.specs[key]
    return AnalyzerJobResult(
        key=key,
        result=ChecksAnalyzerResult(
            key=spec.key,
            name=str(spec.name),
            status="failed",
            summary=summary,
            issue_count=0,
        ),
    )


def degraded_job_result(run: AnalyzerRun, key: str, exc: BaseException) -> AnalyzerJobResult:
    """Turn a raised analyzer into a failure record so the run keeps going."""
    spec = run.specs[key]
    message = analyzer_failure_message(str(spec.name), exc, debug=debug_enabled(run.cfg))
    return _failed_job_result(run, key, message)
