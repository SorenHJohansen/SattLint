"""Counted Change Review work for profiling and benchmark evidence.

The counters are active only inside :func:`measure_review_work`. Production
callers keep their normal behaviour outside that scope, while tests and the
Change Review benchmark can compare cold and warm runs by counted work rather
than only by wall time.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass


@dataclass(slots=True)
class ReviewWorkCounts:
    """Counted work performed while one review is being generated."""

    definition_scans: int = 0
    declaration_index_candidates: int = 0
    declaration_index_lookups: int = 0
    declaration_entries_projected: int = 0
    tree_nodes_indexed: int = 0
    descendant_nodes_visited: int = 0
    moduletype_nodes_scanned: int = 0
    declarations_skipped_by_matching_datecode: int = 0
    definition_source_keys: int = 0
    definition_source_slices: int = 0
    impact_blocks_scanned: int = 0
    review_loads: int = 0
    review_cache_hits: int = 0
    review_cache_misses: int = 0

    def to_dict(self) -> dict[str, int]:
        return {name: int(value) for name, value in asdict(self).items()}


_ACTIVE: ContextVar[ReviewWorkCounts | None] = ContextVar("sattlint_review_work", default=None)


@contextmanager
def measure_review_work() -> Generator[ReviewWorkCounts]:
    """Collect counted work for the duration of one Change Review."""
    counts = ReviewWorkCounts()
    token = _ACTIVE.set(counts)
    try:
        yield counts
    finally:
        _ACTIVE.reset(token)


def _active() -> ReviewWorkCounts | None:
    return _ACTIVE.get()


def record_definition_scans(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.definition_scans += count


def record_declaration_index_candidates(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.declaration_index_candidates += count


def record_declaration_index_lookup(count: int = 1) -> None:
    counts = _active()
    if counts is not None:
        counts.declaration_index_lookups += count


def record_declaration_entries_projected(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.declaration_entries_projected += count


def record_tree_nodes_indexed(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.tree_nodes_indexed += count


def record_descendant_nodes_visited(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.descendant_nodes_visited += count


def record_moduletype_nodes_scanned(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.moduletype_nodes_scanned += count


def record_declarations_skipped_by_matching_datecode(count: int = 1) -> None:
    counts = _active()
    if counts is not None:
        counts.declarations_skipped_by_matching_datecode += count


def record_definition_source_keys(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.definition_source_keys += count


def record_definition_source_slice(count: int = 1) -> None:
    counts = _active()
    if counts is not None:
        counts.definition_source_slices += count


def record_impact_blocks_scanned(count: int) -> None:
    counts = _active()
    if counts is not None:
        counts.impact_blocks_scanned += count


def record_review_load() -> None:
    counts = _active()
    if counts is not None:
        counts.review_loads += 1


def record_review_cache_hit() -> None:
    counts = _active()
    if counts is not None:
        counts.review_cache_hits += 1


def record_review_cache_miss() -> None:
    counts = _active()
    if counts is not None:
        counts.review_cache_misses += 1


__all__ = ["ReviewWorkCounts", "measure_review_work"]
