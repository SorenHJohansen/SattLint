"""Cache provenance owned by one project graph.

A graph is stored in the project-level analysis cache only when the loader can
prove it current. This value records the key it was stored under, the files that
key was computed from, and whether the graph itself came back from the cache.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


def _manifest_files_factory() -> frozenset[Path]:
    return frozenset()


@dataclass
class CacheProvenance:
    """Which cache produced a graph, and the files that key it."""

    #: Project-level analysis cache key, or ``None`` when the graph was not
    #: stored and cannot be keyed against.
    analysis_cache_key: str | None = None
    #: The files the analysis cache key was computed from.
    analysis_manifest_files: frozenset[Path] = field(default_factory=_manifest_files_factory)
    #: True only when the whole graph was replayed from the analysis cache. The
    #: timing measurements then describe the load that stored it, not this run.
    loaded_from_cache: bool = False


__all__ = ["CacheProvenance"]
