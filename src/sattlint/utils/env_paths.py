"""Neutral environment-directory helpers shared by config and cache."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["absolute_env_dir"]


def absolute_env_dir(variable: str) -> Path | None:
    """The absolute directory named by *variable*, or ``None`` when unusable.

    An empty value, whitespace, or a relative path cannot name a base directory
    (``Path("")`` is the current directory), so each yields ``None`` and the
    caller applies the platform default. A caller that has a valid value never
    evaluates its default.
    """
    value = os.environ.get(variable, "").strip()
    if not value:
        return None
    candidate = Path(value)
    return candidate if candidate.is_absolute() else None
