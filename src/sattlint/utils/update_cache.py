"""Lightweight cached-update helpers shared by the CLI and the shell.

This module deliberately imports only the standard library, the version, and
the config path helper. ``--version`` can therefore print a cached advisory
without loading the application layer or the UI.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import cast

from ..__version__ import __version__ as current_version
from ..config.paths import absolute_env_dir, config_path_location

UPDATE_CACHE_FILENAME = "update-check.json"
UPDATE_CHECK_INTERVAL_SECONDS = 24 * 60 * 60

_ENV_DISABLES = ("SATTLINT_NO_UPDATE_CHECK", "NO_UPDATE_CHECK")


def update_cache_path() -> Path:
    """The update-check cache path, matching the main cache directory rule."""
    if os.name == "nt":
        base = absolute_env_dir("APPDATA") or Path.home() / "AppData" / "Roaming"
        return base / "sattlint" / "cache" / UPDATE_CACHE_FILENAME
    base = absolute_env_dir("XDG_CACHE_HOME") or Path.home() / ".cache"
    return base / "sattlint" / UPDATE_CACHE_FILENAME


def read_update_cache(path: Path | None = None) -> dict[str, object] | None:
    try:
        with (update_cache_path() if path is None else path).open("r", encoding="utf-8") as handle:
            payload: object = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    table = cast(dict[object, object], payload)
    return {str(key): value for key, value in table.items()}


def _version_parts(version: str) -> tuple[int, ...] | None:
    parts: list[int] = []
    for part in version.strip().split("."):
        if not part.isdigit():
            return None
        parts.append(int(part))
    return tuple(parts) if parts else None


def is_newer_version(candidate: str, current: str = current_version) -> bool:
    """Whether *candidate* is a newer calendar version than *current*."""
    candidate_parts = _version_parts(candidate)
    current_parts = _version_parts(current)
    if candidate_parts is None or current_parts is None:
        return candidate.strip() != current.strip()
    return candidate_parts > current_parts


def cached_update_notice(path: Path | None = None) -> str | None:
    """The advisory from the cache, with no network access."""
    if update_checks_disabled():
        return None
    payload = read_update_cache(path)
    if not payload:
        return None
    latest = payload.get("latest_version")
    if not isinstance(latest, str) or not is_newer_version(latest):
        return None
    return (
        f"Update available: {latest} (you have {current_version}). "
        "Update with pipx upgrade sattlint, or use your installer's upgrade command."
    )


def update_checks_disabled() -> bool:
    """Whether this environment opts out of release checks."""
    if os.environ.get("CI", "").strip() or os.environ.get("PYTEST_CURRENT_TEST", "").strip():
        return True
    return any(os.environ.get(name, "").strip() for name in _ENV_DISABLES)


def updates_enabled_in_config() -> bool:
    """Read the user-config update toggle without emitting config diagnostics."""
    try:
        with config_path_location().open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return True
    raw_table = cast(dict[str, object], raw)
    updates = raw_table.get("updates")
    if not isinstance(updates, dict):
        return True
    updates_table = cast(dict[str, object], updates)
    enabled = updates_table.get("enabled", True)
    return enabled if isinstance(enabled, bool) else True


__all__ = [
    "UPDATE_CACHE_FILENAME",
    "UPDATE_CHECK_INTERVAL_SECONDS",
    "cached_update_notice",
    "is_newer_version",
    "read_update_cache",
    "update_cache_path",
    "update_checks_disabled",
    "updates_enabled_in_config",
]
