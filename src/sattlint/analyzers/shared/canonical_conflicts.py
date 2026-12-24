"""Canonical-path overlap helpers shared by analyzers."""

from __future__ import annotations

from ...resolution.paths import CanonicalPath


def paths_conflict(a: CanonicalPath, b: CanonicalPath) -> bool:
    a_key = a.key()
    b_key = b.key()
    if len(a_key) <= len(b_key):
        return b_key[: len(a_key)] == a_key
    return a_key[: len(b_key)] == b_key


def conflict_rep(a: CanonicalPath, b: CanonicalPath) -> CanonicalPath:
    if len(a.segments) <= len(b.segments):
        return a
    return b


__all__ = ["conflict_rep", "paths_conflict"]
