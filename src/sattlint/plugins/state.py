"""User-level plugin state: disabled distributions and managed installs."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import suppress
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

_STATE_VERSION = 1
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


def _parse_state(raw: object) -> PluginState:
    if not as_mapping(raw):
        return PluginState()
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


def load_plugin_state(path: Path | None = None) -> PluginState:
    state_path = plugin_state_path() if path is None else path
    try:
        text = state_path.read_text(encoding="utf-8")
    except OSError:
        return PluginState()
    try:
        raw: object = json.loads(text)
    except ValueError:
        return PluginState()
    return _parse_state(raw)


def save_plugin_state(state: PluginState, path: Path | None = None) -> None:
    state_path = plugin_state_path() if path is None else path
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": _STATE_VERSION,
        "disabled": sorted(state.disabled),
        "installations": {
            installation.distribution_key: _installation_to_dict(installation)
            for installation in sorted(state.installations, key=lambda item: item.distribution_key)
        },
    }
    temporary = state_path.with_name(f"{state_path.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with suppress(OSError):
        temporary.chmod(0o600)
    temporary.replace(state_path)


def configure_registry_disabled_plugins(path: Path | None = None) -> frozenset[str]:
    """Apply the user-level disabled plugin list before registry discovery."""
    disabled = load_plugin_state(path).disabled
    plugin_api.set_disabled_plugin_distributions(disabled)
    return disabled


def _replace_installation(state: PluginState, installation: ManagedInstallation) -> PluginState:
    remaining = tuple(item for item in state.installations if item.distribution_key != installation.distribution_key)
    return PluginState(disabled=state.disabled, installations=(*remaining, installation))


def record_managed_installation(installation: ManagedInstallation, path: Path | None = None) -> PluginState:
    state = load_plugin_state(path)
    updated = _replace_installation(state, installation)
    save_plugin_state(updated, path)
    return updated


def remove_managed_installation(distribution_key: str, path: Path | None = None) -> PluginState:
    state = load_plugin_state(path)
    normalized = plugin_api.normalize_distribution_name(distribution_key)
    updated = PluginState(
        disabled=state.disabled - {normalized},
        installations=tuple(item for item in state.installations if item.distribution_key != normalized),
    )
    save_plugin_state(updated, path)
    return updated


def set_distribution_disabled(distribution_key: str, disabled: bool, path: Path | None = None) -> PluginState:
    state = load_plugin_state(path)
    normalized = plugin_api.normalize_distribution_name(distribution_key)
    if not normalized:
        return state
    disabled_keys = set(state.disabled)
    if disabled:
        disabled_keys.add(normalized)
    else:
        disabled_keys.discard(normalized)
    updated = PluginState(disabled=frozenset(disabled_keys), installations=state.installations)
    save_plugin_state(updated, path)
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
