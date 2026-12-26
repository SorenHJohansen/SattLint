"""Analysis report cache orchestration.

Builds and drives the :class:`AnalysisReportCache` used to memoize analyzer
reports against the file snapshot the loaded project recorded. These helpers
are orchestration over the ``cache`` subsystem, so they accept injected
callables and stay independent of CLI/output concerns.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import cast

from .. import cache as cache_module
from ..cache import AnalysisReportCache
from ..config.types import ConfigDict
from ..models.project_graph import ProjectGraph

log = logging.getLogger("SattLint")


def create_analysis_report_cache(
    cfg: ConfigDict,
    *,
    use_cache: bool,
    debug_enabled_fn: Callable[[ConfigDict], bool],
    analysis_report_cache_cls: type[AnalysisReportCache],
    get_cache_dir_fn: Callable[[], Path | None],
    analyzer_versions: Mapping[str, str | None] | None = None,
) -> AnalysisReportCache | None:
    if not use_cache:
        if log.isEnabledFor(logging.DEBUG):
            log.debug("Analysis report cache disabled by configuration")
        return None
    if debug_enabled_fn(cfg):
        if log.isEnabledFor(logging.DEBUG):
            log.debug("Analysis report cache disabled in debug mode")
        return None
    cache_dir = get_cache_dir_fn()
    if cache_dir is None:
        log.debug("Analysis report cache unavailable: the cache directory cannot be created")
        return None
    report_cache = cache_module.build_analysis_report_cache(cache_dir, analysis_report_cache_cls)
    if report_cache is None:
        # An unusable cache location must degrade to "no cache", not abort the analysis.
        log.debug("Analysis report cache unavailable: the cache directory cannot be used")
    elif analyzer_versions:
        report_cache.prune_stale_analyzers(analyzer_versions)
    return report_cache


def graph_analysis_cache_metadata(graph: ProjectGraph) -> tuple[str, frozenset[Path]] | None:
    cache_key = graph.cache_provenance.analysis_cache_key
    if not cache_key:
        return None

    manifest_files = graph.cache_provenance.analysis_manifest_files
    if not manifest_files:
        return None

    return cache_key, manifest_files


def graph_analysis_manifest_snapshot(graph: ProjectGraph) -> cache_module.ManifestSnapshot | None:
    """The file proof captured while *graph* loaded, when one was recorded."""
    return graph.cache_provenance.analysis_manifest_snapshot


def seed_manifest_snapshot_cache(
    graph: ProjectGraph,
    snapshot_cache: ManifestSnapshotCache,
) -> None:
    """Seed one target's run snapshot cache from the load-time manifest proof."""
    snapshot = graph_analysis_manifest_snapshot(graph)
    if snapshot is None:
        return
    manifest_files = graph.cache_provenance.analysis_manifest_files
    if manifest_files:
        snapshot_cache.seed(manifest_files, snapshot)


class ManifestSnapshotCache:
    """One captured snapshot per target, proven again before every save.

    Every analyzer of a target sees the same manifest files. Capturing the file
    digests once per target and checking the cheap stat proof before each save
    keeps the same strict edit protection while avoiding a full re-hash for every
    analyzer. Once the proof moves, later saves for that target are refused
    rather than pairing an older graph with newer bytes.
    """

    def __init__(self) -> None:
        self._snapshots: dict[frozenset[Path], cache_module.ManifestSnapshot | None] = {}

    def snapshot_for(self, files: Iterable[Path]) -> cache_module.ManifestSnapshot | None:
        key = frozenset(files)
        if key in self._snapshots:
            existing = self._snapshots[key]
            if existing is not None and cache_module.manifest_snapshot_matches_sources(existing):
                return existing
            return None
        captured = cache_module.capture_manifest_snapshot(key)
        self._snapshots[key] = captured
        return captured

    def seed(self, files: Iterable[Path], snapshot: cache_module.ManifestSnapshot) -> None:
        """Use the load-time proof as this target's manifest snapshot."""
        self._snapshots[frozenset(files)] = snapshot


def _load_current_report(report_cache: AnalysisReportCache, cache_key: str) -> Mapping[str, object] | None:
    """A report entry that its own manifest has already proven current."""
    payload = report_cache.load(cache_key)
    if payload is None:
        return None
    return cast(Mapping[str, object], payload) if isinstance(payload, Mapping) else None


def run_with_analysis_report_cache[ReportT](
    graph: ProjectGraph,
    *,
    report_cache: AnalysisReportCache | None,
    analyzer_cache_key: str,
    run_fn: Callable[[], ReportT],
    compute_analysis_report_cache_key_fn: Callable[[str, str], str],
    snapshot_cache: ManifestSnapshotCache | None = None,
    on_cache_hit: Callable[[bool], None] | None = None,
) -> ReportT:
    metadata = graph_analysis_cache_metadata(graph)
    if report_cache is None or metadata is None:
        if report_cache is not None and metadata is None and log.isEnabledFor(logging.DEBUG):
            log.debug("Analysis report cache bypassed: graph missing cache metadata for %s", analyzer_cache_key)
        return run_fn()

    project_cache_key, manifest_files = metadata
    cache_key = compute_analysis_report_cache_key_fn(project_cache_key, analyzer_cache_key)
    cached_map = _load_current_report(report_cache, cache_key)
    if cached_map is not None and "report" in cached_map:
        if log.isEnabledFor(logging.DEBUG):
            log.debug("Analysis report cache hit: %s", analyzer_cache_key)
        if on_cache_hit is not None:
            on_cache_hit(cached_map.get("presented") is True)
        return cast(ReportT, cached_map["report"])

    if log.isEnabledFor(logging.DEBUG):
        log.debug("Analysis report cache miss: %s", analyzer_cache_key)

    # Capture the file snapshot before the analysis runs. A file that changes
    # while the analyzer works would otherwise be paired with a report that
    # describes the older bytes, and every later warm run would replay it. The
    # cache refuses the write when any digest moved, so a failed capture means
    # there is nothing to prove and the entry is not written at all.
    snapshot = (
        snapshot_cache.snapshot_for(manifest_files)
        if snapshot_cache is not None
        else cache_module.capture_manifest_snapshot(manifest_files)
    )
    report = run_fn()
    if snapshot is not None:
        report_cache.save(
            cache_key,
            report=cache_module.cacheable_report_payload(report),
            files=manifest_files,
            snapshot=snapshot,
        )
    return report
