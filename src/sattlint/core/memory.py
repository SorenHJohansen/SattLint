"""Helpers for keeping a long analysis run close to its live heap.

Dropping the graph and analyzer references at a target boundary already frees
the objects. What a boundary cannot free on its own is the allocator's
high-water mark: CPython keeps freed arenas, and glibc keeps freed heap, so a
run that peaked once stays at that peak.

Collecting at every boundary does not change that peak, and it costs real time:
a cycle collection walks every tracked object, and a large parsed project is
mostly tracked objects. The release is therefore sampled: the sampler looks at
the process RSS every few targets and releases only when the footprint grew by
a meaningful amount since the previous release, which is the case the release
exists for.
"""

from __future__ import annotations

import ctypes
import gc
import os
import sys
from typing import Any, Final

#: Targets between two RSS samples. Loading a target is the expensive part, so
#: a sample that finds no growth costs one small file read every N targets.
DEFAULT_SAMPLE_INTERVAL: Final = 16

#: Growth above the previous release point that makes a release worthwhile.
#: Anything smaller is measurement noise or arena reuse, not a leak.
DEFAULT_GROWTH_THRESHOLD_BYTES: Final = 16 * 1024 * 1024

#: Page size used when the platform does not expose ``sysconf``.
_FALLBACK_PAGE_SIZE: Final = 4096

_trim_function: Any | None = None
_trim_resolved = False


def _malloc_trim_fn() -> Any | None:
    """Resolve ``malloc_trim`` once; it does not exist outside glibc systems."""
    global _trim_function, _trim_resolved
    if _trim_resolved:
        return _trim_function
    _trim_resolved = True
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL("libc.so.6")
        trim = libc.malloc_trim
    except (OSError, AttributeError):
        return None
    trim.argtypes = [ctypes.c_size_t]
    trim.restype = ctypes.c_int
    _trim_function = trim
    return trim


def _page_size() -> int:
    """The kernel page size, which is the unit ``/proc/self/statm`` reports."""
    sysconf = getattr(os, "sysconf", None)
    if sysconf is None:
        return _FALLBACK_PAGE_SIZE
    try:
        return int(sysconf("SC_PAGE_SIZE"))
    except (OSError, ValueError):
        return _FALLBACK_PAGE_SIZE


def current_rss_bytes() -> int | None:
    """This process's resident set size, or ``None`` where it is not readable.

    Linux exposes it as one small read of ``/proc/self/statm``. macOS and
    Windows would each need a different query, and neither has ``malloc_trim``,
    so a release there could only cost a collection; ``None`` keeps the
    sampler out of the way instead of guessing.
    """
    if not sys.platform.startswith("linux"):
        return None
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            resident_pages = int(handle.read().split()[1])
    except (OSError, IndexError, ValueError):
        return None
    return resident_pages * _page_size()


def release_unused_memory() -> None:
    """Collect cycles and ask the C allocator to return free heap.

    This is the expensive primitive; call it from
    :meth:`MemoryReleaseSampler.release_if_grown` rather than at every target
    boundary. Platforms without ``malloc_trim`` only pay for the collection.
    """
    gc.collect()
    trim = _malloc_trim_fn()
    if trim is not None:
        trim(0)


class MemoryReleaseSampler:
    """Decide when a target boundary should hand unused heap back.

    One sampler belongs to one run. It counts target boundaries and samples the
    process RSS every ``sample_interval`` of them; a release happens only when
    the RSS grew by ``growth_threshold_bytes`` since the previous release. The
    first sample records the starting footprint without releasing, because a
    footprint that never grew has nothing to hand back.
    """

    __slots__ = (
        "_baseline_rss_bytes",
        "_targets_since_sample",
        "growth_threshold_bytes",
        "sample_interval",
    )

    def __init__(
        self,
        *,
        sample_interval: int = DEFAULT_SAMPLE_INTERVAL,
        growth_threshold_bytes: int = DEFAULT_GROWTH_THRESHOLD_BYTES,
    ) -> None:
        if sample_interval < 1:
            raise ValueError(f"sample_interval must be one or greater, got {sample_interval}")
        if growth_threshold_bytes < 1:
            raise ValueError(f"growth_threshold_bytes must be one or greater, got {growth_threshold_bytes}")
        self.sample_interval = sample_interval
        self.growth_threshold_bytes = growth_threshold_bytes
        self._targets_since_sample = 0
        self._baseline_rss_bytes: int | None = None

    def release_if_grown(self) -> bool:
        """Count one target boundary and release when the footprint grew.

        Returns whether a release ran, so a caller or a test can observe the
        decision without measuring the process.
        """
        self._targets_since_sample += 1
        if self._targets_since_sample < self.sample_interval:
            return False
        self._targets_since_sample = 0
        rss_bytes = current_rss_bytes()
        if rss_bytes is None:
            return False
        baseline = self._baseline_rss_bytes
        if baseline is None:
            self._baseline_rss_bytes = rss_bytes
            return False
        if rss_bytes - baseline < self.growth_threshold_bytes:
            return False
        release_unused_memory()
        # The next comparison starts from what the release left behind, so a
        # footprint that stays at its post-release level is not released again.
        self._baseline_rss_bytes = current_rss_bytes()
        return True


__all__ = ["MemoryReleaseSampler", "current_rss_bytes", "release_unused_memory"]
