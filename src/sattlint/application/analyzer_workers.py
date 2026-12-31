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

import hashlib
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import cast

from sattlint.parser_api import BasePicture

from ..analyzers import registry as analysis_dispatch_module
from ..analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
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
from ..parser_api import SattLineProgram, SattLineProject
from ..project import cache as report_cache_module
from ..project.support import configured_icf_files
from ..reporting.target_report import normalize_report_target_name
from .checks_results import ChecksAnalyzerResult, ReportDetail
from .findings import extract_report_findings
from .snapshot_adapter import MemoizedSnapshotAdapter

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


def _publishes_shared_artifacts_for_selected_consumers(run: AnalyzerRun, key: str) -> bool:
    """Whether *key* publishes shared artifacts that a selected group member consumes.

    Analyzers earlier in a ``SEQUENTIAL_GROUPS`` entry publish state that later
    members read through ``AnalysisSharedArtifacts``. The per-unit result cache
    returns early on a hit without running the analyzer body, so the publish
    never happens and consumers silently fall back to re-doing the producer's
    work. When a consumer is selected, the producer must run so the shared
    artifacts are available; the cache is skipped for that producer.
    """
    selected = set(run.specs)
    for group in SEQUENTIAL_GROUPS:
        if key not in group:
            continue
        key_index = group.index(key)
        for later_key in group[key_index + 1 :]:
            if later_key in selected:
                return True
    return False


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
    #: Memoizing snapshot adapter shared by every analyzer in this run, so the
    #: datecode digests compute once per unit per run instead of once per
    #: analyzer. Injected by the target execution whenever the per-unit result
    #: cache is active; ``None`` for runs that never compute cache coordinates.
    snapshot_adapter: MemoizedSnapshotAdapter | None = None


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


def _graphics_companion_digest(project: SattLineProject, program: SattLineProgram) -> str | None:
    """SHA-256 of the unit's graphics companion file, or ``None`` when absent.

    The companion path is derived from the program's source path and recorded
    graphics extension, mirroring the parser's own derivation. The content
    proof comes from the project's recorded source snapshots, so no disk read
    is needed. Returns ``None`` when the companion was not loaded or its
    snapshot is unavailable (fail closed).
    """
    if program.graphics is None or program.source_path is None:
        return None
    extension = program.format.graphics_ext
    if extension is None:
        suffix = program.source_path.suffix.lower()
        if suffix == ".s":
            extension = ".g"
        elif suffix == ".x":
            extension = ".y"
        else:
            return None
    try:
        companion_path = program.source_path.with_suffix(extension)
    except ValueError:
        return None
    snapshot = project.source_snapshots.get(companion_path)
    return snapshot.sha256 if snapshot is not None else None


def _distribution_companion_digest(project: SattLineProject, program: SattLineProgram) -> str | None:
    """SHA-256 of the unit's distribution companion file, or ``None`` when absent."""
    if program.distribution_path is None:
        return None
    snapshot = project.source_snapshots.get(program.distribution_path)
    return snapshot.sha256 if snapshot is not None else None


def _icf_digest(cfg: ConfigDict) -> str | None:
    """Combined SHA-256 over all configured ICF files, or ``None`` when none exist.

    The digest covers both file paths and content bytes, so adding, removing,
    or editing any ICF file changes the digest. This is a project-level
    artifact: the same digest applies to every unit.
    """
    _icf_dir, icf_files = configured_icf_files(cfg)
    if not icf_files:
        return None
    hasher = hashlib.sha256()
    for path in sorted(icf_files):
        hasher.update(str(path).encode("utf-8"))
        try:
            hasher.update(path.read_bytes())
        except OSError:
            return None
    return hasher.hexdigest()


def _invocation_path_digest(project: SattLineProject, unit_name: str) -> str | None:
    """SHA-256 over the unit's module-type instantiation graph edges.

    Covers invocation paths (source, target, instance name, module path) and
    parameter mappings that findings reference. Returns ``None`` when the
    graph cannot be computed (fail closed).
    """
    try:
        graph = project.moduletype_instantiation_graph(unit_name)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        return None
    hasher = hashlib.sha256()
    for edge in sorted(graph.edges, key=lambda e: (e.source_key, e.target_key or "", e.instance_name, e.module_path)):
        hasher.update(edge.source_key.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update((edge.target_key or "").encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(edge.instance_name.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(edge.moduletype_name.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(":".join(edge.module_path).encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(b"1" if edge.resolved else b"0")
        hasher.update(b"\0")
    return hasher.hexdigest()


def _unit_cache_coordinates(
    run: AnalyzerRun,
    spec: AnalyzerSpec,
) -> tuple[str, str, str] | None:
    """Compute ``(unit_key, unit_datecode_digest, entry_digest)`` for per-unit caching.

    Returns ``None`` when per-unit caching does not apply: the feature is not
    enabled (``SATTLINT_UNIT_RESULT_CACHE``), the analyzer has not been
    migrated (empty ``result_cache_version``), the analyzer declared itself
    not cacheable (``cacheable`` is False), does not declare per-unit
    granularity, its scope is PROJECT, or any datecode-carrying declaration in
    the unit or its dependency boundary is untrusted (fail closed: never serve
    a stale result).

    The cache identity uses datecode-based digests from the parser:
    ``unit_datecode_digest`` hashes the trusted effective datecodes of all
    datecode-carrying declarations in the unit, and
    ``boundary_datecode_digest`` hashes the trusted effective datecodes of
    visible exported definitions from dependency units. Both return ``None``
    when any declaration is untrusted (missing datecode, conflict, duplicate,
    incomplete range), which fails closed.

    The boundary digest reads, hashes, and decodes every dependency source
    file, so it is computed only for CLOSURE and TARGET_GRAPH scopes that
    read the dependency boundary. UNIT-scope analyzers pass ``None`` for the
    boundary digest, which ``compute_unit_result_cache_key`` excludes from
    the key payload for those scopes.

    Artifact digests (sidecar, graphics, distribution, ICF, invocation paths)
    are computed only when the analyzer declares the corresponding artifact in
    ``input_artifacts``. This is the scope-aware invalidation: an edit to an
    artifact the analyzer does not read does not change its cache key.

    The datecode digests come from the run's shared memoizing snapshot
    adapter, so they compute once per unit per run no matter how many
    cache-enabled analyzers ask for them.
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
    # An analyzer that declares itself not cacheable always runs: its findings
    # are never stored in or served from the per-unit result cache.
    if not getattr(spec, "cacheable", True):
        return None
    output_granularity = getattr(spec, "output_granularity", AnalyzerOutputGranularity.PER_TARGET)
    input_scope = getattr(spec, "input_scope", AnalyzerInputScope.PROJECT)
    if output_granularity != AnalyzerOutputGranularity.PER_UNIT:
        return None
    if input_scope == AnalyzerInputScope.PROJECT:
        return None

    adapter = run.snapshot_adapter
    if adapter is None:
        raise RuntimeError(
            "no shared snapshot adapter was injected for this target run, so cache coordinates cannot be computed"
        )

    project = run.graph.project

    try:
        unit_name = run.graph.program_name_for(run.context.base_picture)
        unit_digest = adapter.unit_datecode_digest(unit_name)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        return None

    # Fail closed: None means untrusted datecodes (conflict, duplicate,
    # missing datecode, incomplete range). Never serve a stale result.
    if unit_digest is None:
        return None

    # The boundary digest reads, hashes, and decodes every dependency source
    # file, so compute it only for scopes that read the dependency boundary.
    # UNIT-scope analyzers never include it in the cache key.
    boundary_digest: str | None = None
    if input_scope in (AnalyzerInputScope.CLOSURE, AnalyzerInputScope.TARGET_GRAPH):
        try:
            boundary_digest = adapter.boundary_datecode_digest(unit_name)
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            return None
        if boundary_digest is None:
            return None

    # Compute artifact digests only for artifacts the analyzer declares.
    # compute_unit_result_cache_key includes each digest in the key payload
    # only when the matching artifact is in spec.input_artifacts, so passing
    # None for undeclared artifacts is safe and avoids unnecessary work.
    artifacts: set[AnalyzerInputArtifact] = set(getattr(spec, "input_artifacts", ()))
    program = project.get(unit_name)

    sidecar_digest: str | None = None
    if AnalyzerInputArtifact.SIDECAR in artifacts:
        sidecar_digest = adapter.sidecar_fingerprint(unit_name).sha256

    graphics_digest: str | None = None
    if AnalyzerInputArtifact.GRAPHICS in artifacts:
        graphics_digest = _graphics_companion_digest(project, program)

    distribution_digest: str | None = None
    if AnalyzerInputArtifact.DISTRIBUTION in artifacts:
        distribution_digest = _distribution_companion_digest(project, program)

    icf_digest: str | None = None
    if AnalyzerInputArtifact.ICF in artifacts:
        icf_digest = _icf_digest(run.cfg)

    invocation_path_digest: str | None = None
    if AnalyzerInputArtifact.INVOCATION_PATHS in artifacts:
        invocation_path_digest = _invocation_path_digest(project, unit_name)

    entry_digest = compute_unit_result_cache_key(
        spec,
        unit_snapshot_digest=unit_digest,
        referenced_boundary_digest=boundary_digest,
        sidecar_digest=sidecar_digest,
        graphics_digest=graphics_digest,
        distribution_digest=distribution_digest,
        icf_digest=icf_digest,
        invocation_path_digest=invocation_path_digest,
    )
    return (unit_name, unit_digest, entry_digest)


def analyze_job(run: AnalyzerRun, key: str) -> AnalyzerJobResult:
    """Run one analyzer and normalize its report into a result record.

    Raises whatever the analyzer raises; the caller decides whether that becomes
    a failure record (``degraded_job_result``) or a cancellation.
    """
    spec = run.specs[key]
    started_at = perf_counter()
    presented_cache_hit = False

    # Analyzers that publish shared artifacts for selected SEQUENTIAL_GROUP
    # consumers must run their body on every pass: the per-unit cache early
    # return would skip the publication and force consumers onto their slow
    # path. Skip the cache entirely for these producers.
    cache_skipped_for_shared_artifacts = _publishes_shared_artifacts_for_selected_consumers(run, key)

    # Per-unit result cache: skip the analyzer entirely when a proven-current
    # entry exists for this unit. Coordinates are computed once here and
    # reused for the save path below, so the expensive digest computation
    # runs at most once per analyzer per target.
    coords: tuple[str, str, str] | None = None
    if run.unit_result_cache is not None and not cache_skipped_for_shared_artifacts:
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

    # Save to the per-unit result cache for future warm runs, reusing the
    # coordinates computed before the analyzer ran.
    if run.unit_result_cache is not None and not cache_skipped_for_shared_artifacts and coords is not None:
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
