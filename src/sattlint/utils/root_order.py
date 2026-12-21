"""The root ordering rule shared by discovery, validation, and preflight.

The parser owns the lookup order: earlier roots win, a repeated resolved path is
dropped, and a later root whose directory name matches an earlier library name
under the language fold is shadowed. This module keeps the caller's original
entry values (for example the configured kind) while applying that parser rule.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from sattlint.parser_api import ordered_lookup_bases

__all__ = ["ordered_root_entries", "ordered_roots", "search_order"]


def _resolved_path(root: Path) -> Path:
    try:
        return root.resolve()
    except (OSError, RuntimeError):
        return root


def search_order[T](items: Iterable[T], root_of: Callable[[T], Path]) -> tuple[T, ...]:
    """Return ``items`` in parser lookup order, keeping each original item.

    ``root_of`` selects the configured path an item carries. The parser owns
    path resolution, duplicate-path removal, and shadowed-library removal; this
    wrapper maps the surviving paths back to the caller's entries.
    """
    all_items = list(items)
    if not all_items:
        return ()
    survivors = ordered_lookup_bases([root_of(item) for item in all_items])
    by_path: dict[Path, T] = {}
    for item in all_items:
        resolved = _resolved_path(root_of(item))
        by_path.setdefault(resolved, item)
    return tuple(by_path[path] for path in survivors)


def ordered_roots(roots: Iterable[Path]) -> tuple[Path, ...]:
    """Configured roots in loader order, with duplicate and shadowed roots dropped."""
    return search_order(roots, _root_path)


def ordered_root_entries(entries: Iterable[tuple[Path, str]]) -> tuple[tuple[Path, str], ...]:
    """Root entries in loader order, carrying each entry's kind through."""
    return search_order(entries, _entry_root)


def _root_path(root: Path) -> Path:
    return root


def _entry_root(entry: tuple[Path, str]) -> Path:
    return entry[0]
