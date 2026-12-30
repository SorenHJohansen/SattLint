# pyright: reportPrivateUsage=false
"""Analysis report cache manager wiring for sattlint.cache."""

from __future__ import annotations

from pathlib import Path
from threading import Lock

from .. import cache as cache_module
from .classes import AnalysisReportCache
from .unit_results import UnitResultCache


class CacheManager:
    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        analysis_report_cache_cls: type[AnalysisReportCache] = AnalysisReportCache,
    ) -> None:
        resolved_cache_dir = cache_module.get_cache_dir() if cache_dir is None else cache_dir
        self.cache_dir = resolved_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._analysis_report_cache_cls = analysis_report_cache_cls
        self._analysis_report_cache: AnalysisReportCache | None = None
        self._unit_result_cache: UnitResultCache | None = None

    @property
    def analysis_report_cache(self) -> AnalysisReportCache:
        if self._analysis_report_cache is None:
            self._analysis_report_cache = self._analysis_report_cache_cls(self.cache_dir)
        return self._analysis_report_cache

    @property
    def unit_result_cache(self) -> UnitResultCache:
        if self._unit_result_cache is None:
            self._unit_result_cache = UnitResultCache(self.cache_dir)
        return self._unit_result_cache


# The manager memo is a small process cache, not a permanent registry: a
# caller that asks for many cache roots must not grow it without bound.
_CACHE_MANAGERS: dict[Path, CacheManager] = {}
_CACHE_MANAGER_LIMIT = 4
#: Analysis runs can share the process with a worker thread; the memo is small,
#: so a single lock around lookups keeps two builders from racing the eviction.
_CACHE_MANAGERS_LOCK = Lock()


def get_cache_manager(
    cache_dir: Path | None = None,
    *,
    analysis_report_cache_cls: type[AnalysisReportCache] = AnalysisReportCache,
) -> CacheManager:
    raw_cache_dir = cache_module.get_cache_dir() if cache_dir is None else cache_dir
    resolved_cache_dir = cache_module._normalize_cache_dir(raw_cache_dir)
    if analysis_report_cache_cls is not AnalysisReportCache:
        return CacheManager(raw_cache_dir, analysis_report_cache_cls=analysis_report_cache_cls)

    with _CACHE_MANAGERS_LOCK:
        manager = _CACHE_MANAGERS.get(resolved_cache_dir)
        if manager is None:
            if len(_CACHE_MANAGERS) >= _CACHE_MANAGER_LIMIT:
                _CACHE_MANAGERS.pop(next(iter(_CACHE_MANAGERS)))
            manager = CacheManager(resolved_cache_dir)
            _CACHE_MANAGERS[resolved_cache_dir] = manager
    return manager


def build_analysis_report_cache(
    cache_dir: Path,
    analysis_report_cache_cls: type[AnalysisReportCache] = AnalysisReportCache,
) -> AnalysisReportCache | None:
    """Build the analysis-report cache, or return ``None`` when the location is unusable.

    The report cache is an optimisation, so an unwritable or blocked cache
    location must not stop an analysis run.
    """
    try:
        return get_cache_manager(
            cache_dir,
            analysis_report_cache_cls=analysis_report_cache_cls,
        ).analysis_report_cache
    except OSError:
        return None


def build_unit_result_cache(cache_dir: Path) -> UnitResultCache | None:
    """Build the unit-result cache, or return ``None`` when the location is unusable.

    The unit result cache is an optimisation, so an unwritable or blocked
    cache location must not stop an analysis run.
    """
    try:
        return get_cache_manager(cache_dir).unit_result_cache
    except OSError:
        return None
