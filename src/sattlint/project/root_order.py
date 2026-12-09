"""Compatibility re-export of the root ordering rule in :mod:`sattlint.utils.root_order`.

The rule moved out of the project package so the configuration layer no longer
depends on the loader. Callers should import from
:mod:`sattlint.utils.root_order`; this module stays only for the modules that
still import the old path.
"""

from __future__ import annotations

from ..utils.root_order import ordered_root_entries, ordered_roots, search_order

__all__ = ["ordered_root_entries", "ordered_roots", "search_order"]
