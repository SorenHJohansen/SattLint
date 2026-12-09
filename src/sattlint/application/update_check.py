"""Cached PyPI release check for the interactive shell and CLI advisory.

The check never installs anything. It reads the PyPI JSON document, compares
the published version with this build, and caches the result so a command never
pays for a network call it did not ask for.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast
from urllib.error import URLError
from urllib.request import urlopen

from .. import __version__ as current_version
from ..utils.update_cache import (
    UPDATE_CHECK_INTERVAL_SECONDS,
    cached_update_notice,
    is_newer_version,
    read_update_cache,
    update_cache_path,
    update_checks_disabled,
    updates_enabled_in_config,
)

UPDATE_CHECK_URL = "https://pypi.org/pypi/sattlint/json"
UPDATE_CHECK_TIMEOUT_SECONDS = 2.0
_MAX_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class UpdateStatus:
    """One cached update-check result."""

    current_version: str
    latest_version: str | None
    checked_at: float | None
    update_available: bool
    error: str | None = None

    @property
    def advisory(self) -> str | None:
        if not self.update_available or self.latest_version is None:
            return None
        return (
            f"Update available: {self.latest_version} (you have {self.current_version}). "
            "Update with pipx upgrade sattlint, or use your installer's upgrade command."
        )


def _write_cache(path: Path, payload: Mapping[str, object]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        return


def _status_from_cache(payload: Mapping[str, object] | None) -> UpdateStatus | None:
    if not payload:
        return None
    latest = payload.get("latest_version")
    checked_at = payload.get("checked_at")
    error = payload.get("error")
    checked_at_value = (
        float(checked_at) if isinstance(checked_at, int | float) and not isinstance(checked_at, bool) else None
    )
    return UpdateStatus(
        current_version=current_version,
        latest_version=latest if isinstance(latest, str) else None,
        checked_at=checked_at_value,
        update_available=isinstance(latest, str) and is_newer_version(latest),
        error=error if isinstance(error, str) else None,
    )


def _fetch_latest_version(url: str, *, timeout: float) -> tuple[str | None, str | None]:
    try:
        with urlopen(url, timeout=timeout) as response:
            payload: object = json.loads(response.read(_MAX_RESPONSE_BYTES).decode("utf-8"))
    except (OSError, URLError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "PyPI response was not a JSON object."
    table = cast(dict[object, object], payload)
    info = table.get("info")
    if not isinstance(info, dict):
        return None, "PyPI response did not contain release information."
    info_table = cast(dict[object, object], info)
    version = info_table.get("version")
    if not isinstance(version, str) or not version.strip():
        return None, "PyPI response did not contain a release version."
    return version.strip(), None


def check_for_update(
    *,
    refresh: bool,
    force: bool = False,
    enabled: bool = True,
    cache_path: Path | None = None,
    now: float | None = None,
    fetcher: Callable[..., tuple[str | None, str | None]] | None = None,
) -> UpdateStatus | None:
    """Return the current update status, optionally refreshing the cache.

    ``refresh=False`` never touches the network. ``force=True`` bypasses the
    daily freshness window, which is what the App Settings ``Check now`` action
    needs. A disabled environment or configuration returns ``None`` so callers
    can stay silent.
    """
    if not enabled or update_checks_disabled():
        return None
    path = update_cache_path() if cache_path is None else cache_path
    cached = read_update_cache(path)
    status = _status_from_cache(cached)
    now_value = time.time() if now is None else now
    fresh = (
        status is not None
        and status.checked_at is not None
        and max(0.0, now_value - status.checked_at) < UPDATE_CHECK_INTERVAL_SECONDS
    )
    if not force and (fresh or not refresh):
        return status

    fetch = _fetch_latest_version if fetcher is None else fetcher
    latest, error = fetch(UPDATE_CHECK_URL, timeout=UPDATE_CHECK_TIMEOUT_SECONDS)
    checked_at = now_value
    _write_cache(path, {"checked_at": checked_at, "latest_version": latest, "error": error})
    return UpdateStatus(
        current_version=current_version,
        latest_version=latest,
        checked_at=checked_at,
        update_available=latest is not None and is_newer_version(latest),
        error=error,
    )


def update_status_payload(status: UpdateStatus | None) -> dict[str, object] | None:
    return None if status is None else asdict(status)


__all__ = [
    "UPDATE_CHECK_INTERVAL_SECONDS",
    "UPDATE_CHECK_TIMEOUT_SECONDS",
    "UPDATE_CHECK_URL",
    "UpdateStatus",
    "cached_update_notice",
    "check_for_update",
    "is_newer_version",
    "update_checks_disabled",
    "update_status_payload",
    "updates_enabled_in_config",
]
