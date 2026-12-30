# pyright: reportPrivateUsage=false
"""Analysis report cache manager wiring for sattlint.cache."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock

from .. import cache as cache_module
from ..config.analysis import (
    DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
)
from .classes import AnalysisReportCache
from .unit_results import UnitResultCache


def cache_dir_is_writable(cache_dir: Path) -> bool:
    """Whether *cache_dir* exists and the process can write to it.

    Used to fall back to read-only mode when the cache directory is not
    writable, so a read-only mount or a permission change degrades the cache
    instead of disabling it.
    """
    try:
        return cache_dir.is_dir() and os.access(cache_dir, os.W_OK)
    except OSError:
        return False


class CacheManager:
    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        analysis_report_cache_cls: type[AnalysisReportCache] = AnalysisReportCache,
        unit_result_cache_read_only: bool = False,
        unit_result_cache_max_size_bytes: int = DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
        unit_result_cache_max_age_seconds: int = DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    ) -> None:
        resolved_cache_dir = cache_module.get_cache_dir() if cache_dir is None else cache_dir
        self.cache_dir = resolved_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._analysis_report_cache_cls = analysis_report_cache_cls
        self._unit_result_cache_read_only = unit_result_cache_read_only
        self._unit_result_cache_max_size_bytes = unit_result_cache_max_size_bytes
        self._unit_result_cache_max_age_seconds = unit_result_cache_max_age_seconds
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
            self._unit_result_cache = UnitResultCache(
                self.cache_dir,
                read_only=self._unit_result_cache_read_only,
                max_size_bytes=self._unit_result_cache_max_size_bytes,
                max_age_seconds=self._unit_result_cache_max_age_seconds,
            )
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
    unit_result_cache_read_only: bool = False,
    unit_result_cache_max_size_bytes: int = DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
    unit_result_cache_max_age_seconds: int = DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
) -> CacheManager:
    raw_cache_dir = cache_module.get_cache_dir() if cache_dir is None else cache_dir
    resolved_cache_dir = cache_module._normalize_cache_dir(raw_cache_dir)
    has_custom_unit_cache_config = (
        unit_result_cache_read_only
        or unit_result_cache_max_size_bytes != DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES
        or unit_result_cache_max_age_seconds != DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS
    )
    if analysis_report_cache_cls is not AnalysisReportCache or has_custom_unit_cache_config:
        # A custom report cache class, a read-only unit result cache, or
        # non-default eviction bounds get a fresh manager: the memo keyed by
        # directory alone would otherwise return a manager whose unit result
        # cache has the wrong mode or bounds.
        return CacheManager(
            raw_cache_dir,
            analysis_report_cache_cls=analysis_report_cache_cls,
            unit_result_cache_read_only=unit_result_cache_read_only,
            unit_result_cache_max_size_bytes=unit_result_cache_max_size_bytes,
            unit_result_cache_max_age_seconds=unit_result_cache_max_age_seconds,
        )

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


def build_unit_result_cache(
    cache_dir: Path,
    *,
    read_only: bool = False,
    max_size_bytes: int = DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
    max_age_seconds: int = DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
) -> UnitResultCache | None:
    """Build the unit-result cache, or return ``None`` when the location is unusable.

    The unit result cache is an optimisation, so an unwritable or blocked
    cache location must not stop an analysis run. When ``read_only`` is true
    the cache opens for reading only: no directories are created, no entries
    are written, no eviction runs, and no HMAC key is created.
    """
    try:
        return get_cache_manager(
            cache_dir,
            unit_result_cache_read_only=read_only,
            unit_result_cache_max_size_bytes=max_size_bytes,
            unit_result_cache_max_age_seconds=max_age_seconds,
        ).unit_result_cache
    except OSError:
        return None
