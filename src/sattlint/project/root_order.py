"""The one root ordering rule that discovery, validation, and preflight share.

The loader searches ``program_dir`` first, then ``other_lib_dirs``, then
``ABB_lib_dir``. It resolves each root to its real path and keeps one library
per directory name, folded by the language identity rule. A later root that
repeats an earlier real path, or whose directory name repeats an earlier one,
is never reached for any unit. Every SattLint path that lists, validates, or
sizes roots must apply this rule, or it describes a different root set than the
one the loader reads.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path

from ..utils.casefolding import unit_key

__all__ = ["ordered_root_entries", "ordered_roots", "search_order"]


def search_order[T](items: Iterable[T], root_of: Callable[[T], Path]) -> tuple[T, ...]:
    """Return ``items`` in loader order, dropping repeated and shadowed roots.

    ``root_of`` selects the configured path an item carries. The original item
    is kept, so a caller can preserve the kind or any other attribute beside
    the path.
    """
    ordered: list[T] = []
    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    for item in items:
        root = root_of(item)
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            resolved = root
        path_key = os.path.normcase(os.path.realpath(str(resolved)))
        if path_key in seen_paths:
            continue
        name = resolved.name
        if name:
            name_key = unit_key(name)
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
        seen_paths.add(path_key)
        ordered.append(item)
    return tuple(ordered)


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
