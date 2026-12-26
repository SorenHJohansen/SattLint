"""User-level plugin state: disabled distributions and managed installs."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path

from ..analyzers import plugin as plugin_api
from ..config import paths as config_paths
from ..utils.decoding import as_mapping, as_sequence, known_value
from .models import (
    ManagedInstallation,
    PluginAnalyzerInfo,
    PluginSource,
    PluginSourceKind,
    PluginState,
)

log = logging.getLogger("SattLint")

_STATE_VERSION = 1
_LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_STALE_SECONDS = 5.0
_SOURCE_KINDS: tuple[PluginSourceKind, ...] = (
    "package-index",
    "git",
    "wheel",
    "local-directory",
    "unknown",
)


def plugin_state_path() -> Path:
    return config_paths.plugin_state_path_location()


def _source_kind(value: object) -> PluginSourceKind:
    if not isinstance(value, str):
        return "unknown"
    try:
        return known_value(value, _SOURCE_KINDS, error="invalid plugin source kind")
    except ValueError:
        return "unknown"


def _text_value(value: object) -> str:
    return value if isinstance(value, str) else ""


def _source_from_mapping(raw: Mapping[str, object]) -> PluginSource:
    return PluginSource(
        kind=_source_kind(raw.get("kind")),
        value=_text_value(raw.get("value")),
        requested=_text_value(raw.get("requested")),
        editable=raw.get("editable") is True,
    )


def _source_to_dict(source: PluginSource) -> dict[str, object]:
    return {
        "kind": source.kind,
        "value": source.value,
        "requested": source.requested,
        "editable": source.editable,
    }


def _analyzer_from_mapping(raw: Mapping[str, object]) -> PluginAnalyzerInfo | None:
    key = raw.get("key")
    name = raw.get("name")
    if not isinstance(key, str) or not key or not isinstance(name, str):
        return None
    namespaces_raw = raw.get("settings_namespaces")
    namespaces: list[str] = []
    if as_sequence(namespaces_raw):
        namespaces = [item for item in namespaces_raw if isinstance(item, str) and item]
    return PluginAnalyzerInfo(
        key=key,
        name=name,
        category=_text_value(raw.get("category")) or "correctness",
        description=_text_value(raw.get("description")),
        scope=_text_value(raw.get("scope")) or "per-target",
        version=_text_value(raw.get("version")),
        settings_namespaces=tuple(namespaces),
        slow=raw.get("slow") is True,
    )


def _analyzer_to_dict(analyzer: PluginAnalyzerInfo) -> dict[str, object]:
    return {
        "key": analyzer.key,
        "name": analyzer.name,
        "category": analyzer.category,
        "description": analyzer.description,
        "scope": analyzer.scope,
        "version": analyzer.version,
        "settings_namespaces": list(analyzer.settings_namespaces),
        "slow": analyzer.slow,
    }


def _installation_from_mapping(key: str, raw: Mapping[str, object]) -> ManagedInstallation | None:
    distribution = raw.get("distribution")
    if not isinstance(distribution, str) or not distribution:
        return None
    source_raw = raw.get("source")
    source = _source_from_mapping(source_raw) if as_mapping(source_raw) else PluginSource()
    analyzers_raw = raw.get("analyzers")
    analyzers: list[PluginAnalyzerInfo] = []
    if as_sequence(analyzers_raw):
        for item in analyzers_raw:
            if as_mapping(item):
                parsed = _analyzer_from_mapping(item)
                if parsed is not None:
                    analyzers.append(parsed)
    namespaces_raw = raw.get("settings_namespaces")
    namespaces: list[str] = []
    if as_sequence(namespaces_raw):
        namespaces = [item for item in namespaces_raw if isinstance(item, str) and item]
    if not namespaces:
        namespaces = sorted({namespace for analyzer in analyzers for namespace in analyzer.settings_namespaces})
    return ManagedInstallation(
        distribution=distribution,
        distribution_key=plugin_api.normalize_distribution_name(distribution) or key,
        source=source,
        analyzers=tuple(analyzers),
        settings_namespaces=tuple(namespaces),
    )


def _installation_to_dict(installation: ManagedInstallation) -> dict[str, object]:
    return {
        "distribution": installation.distribution,
        "source": _source_to_dict(installation.source),
        "analyzers": [_analyzer_to_dict(analyzer) for analyzer in installation.analyzers],
        "settings_namespaces": list(installation.settings_namespaces),
    }


def _parse_state(raw: Mapping[str, object]) -> PluginState:
    disabled_raw = raw.get("disabled")
    disabled: set[str] = set()
    if as_sequence(disabled_raw):
        for item in disabled_raw:
            if isinstance(item, str):
                key = plugin_api.normalize_distribution_name(item)
                if key:
                    disabled.add(key)
    installations_raw = raw.get("installations")
    installations: list[ManagedInstallation] = []
    if as_mapping(installations_raw):
        for key, value in installations_raw.items():
            if as_mapping(value):
                parsed = _installation_from_mapping(key, value)
                if parsed is not None:
                    installations.append(parsed)
    return PluginState(disabled=frozenset(disabled), installations=tuple(installations))


def _backup_corrupt_state(state_path: Path) -> Path | None:
    candidate = state_path.with_name(f"{state_path.name}.corrupt")
    index = 1
    while candidate.exists():
        candidate = state_path.with_name(f"{state_path.name}.corrupt.{index}")
        index += 1
    try:
        state_path.replace(candidate)
    except OSError:
        return None
    return candidate


def _corrupt_state(state_path: Path, reason: str) -> PluginState:
    backup = _backup_corrupt_state(state_path)
    if backup is None:
        log.warning(
            "Plugin state file %s is corrupt (%s); it could not be preserved. Starting from empty state.",
            state_path,
            reason,
        )
    else:
        log.warning(
            "Plugin state file %s is corrupt (%s); preserved it as %s and started from empty state.",
            state_path,
            reason,
            backup,
        )
    return PluginState()


def _load_plugin_state_unlocked(state_path: Path) -> PluginState:
    try:
        text = state_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return PluginState()
    except OSError as exc:
        log.warning("Could not read plugin state file %s: %s", state_path, exc)
        return PluginState()
    except UnicodeDecodeError as exc:
        return _corrupt_state(state_path, f"invalid UTF-8: {exc}")
    try:
        raw: object = json.loads(text)
    except ValueError as exc:
        return _corrupt_state(state_path, f"invalid JSON: {exc}")
    if not as_mapping(raw):
        return _corrupt_state(state_path, "top-level JSON value is not an object")
    return _parse_state(raw)


def load_plugin_state(path: Path | None = None) -> PluginState:
    state_path = plugin_state_path() if path is None else path
    return _load_plugin_state_unlocked(state_path)


def _lock_path(state_path: Path) -> Path:
    return state_path.with_name(f"{state_path.name}.lock")


def _lock_is_stale(lock_path: Path) -> bool:
    try:
        age = time.time() - lock_path.stat().st_mtime
    except OSError:
        return False
    return age > _LOCK_STALE_SECONDS


@contextmanager
def _state_lock(state_path: Path) -> Generator[None]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _lock_path(state_path)
    deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
    descriptor: int | None = None
    while descriptor is None:
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except (FileExistsError, PermissionError):
            # Windows reports a lock file that another thread is deleting as a
            # permission error instead of FileExistsError. Treat both as
            # contention and retry until the lock is free or the timeout passes.
            if _lock_is_stale(lock_path):
                with suppress(OSError):
                    lock_path.unlink()
                continue
            if time.monotonic() >= deadline:
                raise OSError(f"Timed out waiting for the plugin state lock {lock_path}.") from None
            time.sleep(0.01)
    try:
        yield
    finally:
        with suppress(OSError):
            os.close(descriptor)
        with suppress(OSError):
            lock_path.unlink()


def _save_plugin_state_unlocked(state: PluginState, state_path: Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": _STATE_VERSION,
        "disabled": sorted(state.disabled),
        "installations": {
            installation.distribution_key: _installation_to_dict(installation)
            for installation in sorted(state.installations, key=lambda item: item.distribution_key)
        },
    }
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{state_path.name}.",
        suffix=".tmp",
        dir=state_path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        with suppress(OSError):
            temporary.chmod(0o600)
        os.replace(temporary, state_path)
    except BaseException:
        with suppress(OSError):
            temporary.unlink()
        raise


def save_plugin_state(state: PluginState, path: Path | None = None) -> None:
    state_path = plugin_state_path() if path is None else path
    with _state_lock(state_path):
        _save_plugin_state_unlocked(state, state_path)


def configure_registry_disabled_plugins(path: Path | None = None) -> frozenset[str]:
    """Apply the user-level disabled plugin list before registry discovery."""
    disabled = load_plugin_state(path).disabled
    plugin_api.set_disabled_plugin_distributions(disabled)
    return disabled


def _replace_installation(state: PluginState, installation: ManagedInstallation) -> PluginState:
    remaining = tuple(item for item in state.installations if item.distribution_key != installation.distribution_key)
    return PluginState(disabled=state.disabled, installations=(*remaining, installation))


def _preserve_installation_source(state: PluginState, installation: ManagedInstallation) -> ManagedInstallation:
    if installation.source.kind != "unknown":
        return installation
    existing = next(
        (item for item in state.installations if item.distribution_key == installation.distribution_key),
        None,
    )
    if existing is None or existing.source.kind == "unknown":
        return installation
    return replace(installation, source=existing.source)


def record_managed_installation(installation: ManagedInstallation, path: Path | None = None) -> PluginState:
    state_path = plugin_state_path() if path is None else path
    with _state_lock(state_path):
        state = _load_plugin_state_unlocked(state_path)
        updated = _replace_installation(state, installation)
        _save_plugin_state_unlocked(updated, state_path)
    return updated


def remove_managed_installation(distribution_key: str, path: Path | None = None) -> PluginState:
    state_path = plugin_state_path() if path is None else path
    normalized = plugin_api.normalize_distribution_name(distribution_key)
    with _state_lock(state_path):
        state = _load_plugin_state_unlocked(state_path)
        updated = PluginState(
            disabled=state.disabled - {normalized},
            installations=tuple(item for item in state.installations if item.distribution_key != normalized),
        )
        _save_plugin_state_unlocked(updated, state_path)
    return updated


def set_distribution_disabled(
    distribution_key: str,
    disabled: bool,
    path: Path | None = None,
    *,
    installation: ManagedInstallation | None = None,
) -> PluginState:
    state_path = plugin_state_path() if path is None else path
    normalized = plugin_api.normalize_distribution_name(distribution_key)
    with _state_lock(state_path):
        state = _load_plugin_state_unlocked(state_path)
        if not normalized:
            return state
        installations = state.installations
        if installation is not None:
            preserved = _preserve_installation_source(state, installation)
            installations = _replace_installation(state, preserved).installations
        disabled_keys = set(state.disabled)
        if disabled:
            disabled_keys.add(normalized)
        else:
            disabled_keys.discard(normalized)
        updated = PluginState(disabled=frozenset(disabled_keys), installations=installations)
        _save_plugin_state_unlocked(updated, state_path)
        return updated


__all__ = [
    "configure_registry_disabled_plugins",
    "load_plugin_state",
    "plugin_state_path",
    "record_managed_installation",
    "remove_managed_installation",
    "save_plugin_state",
    "set_distribution_disabled",
]
