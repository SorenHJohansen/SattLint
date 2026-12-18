"""Plugin inventory built from installed distributions and registry state."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import unquote, urlparse

from ..analyzers import plugin as plugin_api
from ..analyzers.framework import AnalyzerSpec
from ..utils.decoding import as_mapping
from . import state as state_module
from .models import (
    PluginAnalyzerInfo,
    PluginEntryPointInfo,
    PluginRecord,
    PluginSource,
    PluginState,
    PluginStatus,
)


class _DistributionMetadata(Protocol):
    def get(self, name: str, /) -> object: ...


class PluginDistribution(Protocol):
    """The importlib.metadata.Distribution surface the inventory reads."""

    @property
    def metadata(self) -> _DistributionMetadata: ...

    @property
    def version(self) -> str: ...

    @property
    def entry_points(self) -> Sequence[metadata.EntryPoint]: ...

    def locate_file(self, path: str) -> Path: ...

    def read_text(self, filename: str) -> str | None: ...


_URL_CREDENTIALS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
_SECRET_QUERY = re.compile(r"(?i)([?&](?:token|password|passwd|secret|key|access_token)=)([^&\s]+)")
_STANDALONE_TOKEN = re.compile(r"\b(?:gh[pous]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b")


def redact_url(value: str) -> str:
    """Remove embedded URL credentials and common secret query values."""
    redacted = _URL_CREDENTIALS.sub(r"\1***@", value)
    return _SECRET_QUERY.sub(r"\1***", redacted)


def redact_sensitive_text(value: str) -> str:
    """Redact credentials and token strings from installer output."""
    redacted = redact_url(value)
    return _STANDALONE_TOKEN.sub("***", redacted)


def _source_value(value: object) -> str:
    return value if isinstance(value, str) else ""


def _local_path_from_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return url


def _source_from_distribution(distribution: PluginDistribution) -> PluginSource:
    try:
        raw_text = distribution.read_text("direct_url.json")
    except OSError:
        return PluginSource()
    if not raw_text:
        return PluginSource()
    try:
        decoded: object = json.loads(raw_text)
    except ValueError:
        return PluginSource()
    if not as_mapping(decoded):
        return PluginSource()
    url = redact_url(_source_value(decoded.get("url")))
    vcs_info = decoded.get("vcs_info")
    if as_mapping(vcs_info):
        requested = _source_value(vcs_info.get("requested_revision"))
        return PluginSource(kind="git", value=url, requested=requested)
    dir_info = decoded.get("dir_info")
    if as_mapping(dir_info):
        return PluginSource(
            kind="local-directory",
            value=_local_path_from_url(url),
            editable=dir_info.get("editable") is True,
        )
    if url.casefold().endswith(".whl"):
        return PluginSource(kind="wheel", value=_local_path_from_url(url))
    return PluginSource()


def _analyzer_from_spec(spec: AnalyzerSpec) -> PluginAnalyzerInfo:
    return PluginAnalyzerInfo(
        key=spec.key,
        name=spec.name,
        category=spec.category,
        description=spec.description,
        scope=spec.scope,
        version=spec.version,
        settings_namespaces=spec.settings_namespaces,
    )


def _plugin_status(
    key: str,
    *,
    enabled: bool,
    failure: str,
    loaded: bool,
    update_version: str,
    pending_restart_keys: frozenset[str],
) -> PluginStatus:
    if key in pending_restart_keys:
        return "restart-required"
    if not enabled:
        return "disabled"
    if failure:
        return "failed"
    if update_version:
        return "update-available"
    if loaded:
        return "active"
    return "installed"


def _entry_points_for(distribution: PluginDistribution) -> tuple[PluginEntryPointInfo, ...]:
    entries = [
        PluginEntryPointInfo(name=entry.name, value=entry.value)
        for entry in distribution.entry_points
        if entry.group == plugin_api.ANALYZER_ENTRY_POINT_GROUP
    ]
    return tuple(sorted(entries, key=lambda entry: (entry.name, entry.value)))


def _location_for(distribution: PluginDistribution) -> str:
    try:
        return str(distribution.locate_file(""))
    except (OSError, TypeError, ValueError):
        return ""


def _display_name(distribution: PluginDistribution) -> str:
    raw_name = distribution.metadata.get("Name") or getattr(distribution, "name", "") or ""
    return str(raw_name).strip() or "<unknown>"


def _distribution_records(
    *,
    state: PluginState,
    runtime: plugin_api.PluginRuntimeSnapshot,
    update_versions: Mapping[str, str],
    pending_restart_keys: frozenset[str],
    distributions: Iterable[PluginDistribution],
) -> list[PluginRecord]:
    stored_by_key = {installation.distribution_key: installation for installation in state.installations}
    records: list[PluginRecord] = []
    for distribution in distributions:
        entry_points = _entry_points_for(distribution)
        if not entry_points:
            continue
        display_name = _display_name(distribution)
        key = (
            "unknown"
            if display_name == "<unknown>"
            else plugin_api.normalize_distribution_name(display_name) or "unknown"
        )
        version = str(getattr(distribution, "version", "") or "")
        stored = stored_by_key.get(key)
        source = (
            stored.source
            if stored is not None and stored.source.kind != "unknown"
            else _source_from_distribution(distribution)
        )
        runtime_specs = tuple(
            spec for spec in runtime.plugin_analyzers if spec.plugin is not None and spec.plugin.distribution_key == key
        )
        if runtime_specs:
            analyzers = tuple(_analyzer_from_spec(spec) for spec in runtime_specs)
        elif stored is not None:
            analyzers = stored.analyzers
        else:
            analyzers = ()
        settings_namespaces = (
            stored.settings_namespaces
            if stored is not None and stored.settings_namespaces
            else tuple(sorted({namespace for analyzer in analyzers for namespace in analyzer.settings_namespaces}))
        )
        failures = tuple(failure.message for failure in runtime.failures if failure.distribution_key == key)
        failure = "; ".join(failures)
        loaded = key in runtime.loaded_distribution_keys or bool(runtime_specs)
        enabled = key not in state.disabled
        update_version = update_versions.get(key, "")
        status = _plugin_status(
            key,
            enabled=enabled,
            failure=failure,
            loaded=loaded,
            update_version=update_version,
            pending_restart_keys=pending_restart_keys,
        )
        records.append(
            PluginRecord(
                distribution=display_name,
                distribution_key=key,
                version=version,
                summary=str(distribution.metadata.get("Summary") or ""),
                location=_location_for(distribution),
                editable=source.editable,
                source=source,
                entry_points=entry_points,
                analyzers=analyzers,
                settings_namespaces=settings_namespaces,
                status=status,
                enabled=enabled,
                loaded=loaded,
                failure=failure,
                update_version=update_version,
            )
        )
    return records


def build_inventory(
    *,
    state: PluginState | None = None,
    runtime: plugin_api.PluginRuntimeSnapshot | None = None,
    update_versions: Mapping[str, str] | None = None,
    pending_restart_keys: Iterable[str] = (),
    pending_removal: Iterable[PluginRecord] = (),
    distributions: Iterable[PluginDistribution] | None = None,
) -> tuple[PluginRecord, ...]:
    """Return the external analyzer plugins installed in the active environment."""
    active_state = state_module.load_plugin_state() if state is None else state
    active_runtime = plugin_api.peek_plugin_runtime_snapshot() if runtime is None else runtime
    updates = {} if update_versions is None else dict(update_versions)
    restart_keys = frozenset(plugin_api.normalize_distribution_name(key) for key in pending_restart_keys)
    discovered = (
        tuple(cast(PluginDistribution, distribution) for distribution in metadata.distributions())
        if distributions is None
        else distributions
    )
    records = _distribution_records(
        state=active_state,
        runtime=active_runtime,
        update_versions=updates,
        pending_restart_keys=restart_keys,
        distributions=discovered,
    )
    present_keys = {record.distribution_key for record in records}
    for removed in pending_removal:
        if removed.distribution_key in present_keys:
            continue
        records.append(
            PluginRecord(
                distribution=removed.distribution,
                distribution_key=removed.distribution_key,
                version=removed.version,
                summary=removed.summary,
                location=removed.location,
                editable=removed.editable,
                source=removed.source,
                entry_points=removed.entry_points,
                analyzers=removed.analyzers,
                settings_namespaces=removed.settings_namespaces,
                status="restart-required",
                enabled=removed.enabled,
                loaded=False,
                failure="",
                update_version="",
            )
        )
    return tuple(sorted(records, key=lambda record: record.distribution.casefold()))


def explain_missing_analyzers(
    keys: Iterable[str],
    *,
    records: Iterable[PluginRecord] | None = None,
) -> tuple[str, ...]:
    """Explain requested analyzer keys that are unavailable because of plugin state."""
    inventory = build_inventory() if records is None else tuple(records)
    owners: dict[str, tuple[PluginRecord, PluginAnalyzerInfo]] = {}
    for record in inventory:
        for analyzer in record.analyzers:
            owners.setdefault(analyzer.key.casefold(), (record, analyzer))
    explanations: list[str] = []
    for raw_key in keys:
        key = raw_key.casefold()
        owner = owners.get(key)
        if owner is None:
            continue
        record, analyzer = owner
        label = f"Analyzer {analyzer.key!r} belongs to plugin {record.distribution!r} ({record.version})"
        if record.status == "restart-required":
            explanations.append(f"{label}, which requires a SattLint restart.")
        elif not record.enabled or record.status == "disabled":
            explanations.append(f"{label}, which is disabled.")
        elif record.status == "failed" or record.failure:
            explanations.append(f"{label}, which failed: {record.failure}")
        else:
            explanations.append(f"{label}, which is not active.")
    return tuple(explanations)


__all__ = [
    "PluginDistribution",
    "build_inventory",
    "explain_missing_analyzers",
    "redact_sensitive_text",
    "redact_url",
]
