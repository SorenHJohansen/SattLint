"""High-level plugin management operations used by the UI."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..analyzers import plugin as plugin_api
from . import installer, state, verification
from .environment import detect_environment
from .models import (
    ManagedInstallation,
    PluginEnvironment,
    PluginInstallRequest,
    PluginOperationResult,
    PluginRecord,
    PluginState,
    PluginVerificationResult,
    ResolutionPreview,
)


@dataclass(frozen=True, slots=True)
class InstallOutcome:
    result: PluginOperationResult
    verification: PluginVerificationResult | None
    distribution_key: str


@dataclass(frozen=True, slots=True)
class UpdateCheckOutcome:
    updates: tuple[tuple[str, str], ...] = ()
    errors: tuple[str, ...] = ()

    def as_mapping(self) -> dict[str, str]:
        return dict(self.updates)


def _failed_outcome(
    error: str,
    *,
    distribution_key: str = "",
    cancelled: bool = False,
    output: str = "",
) -> InstallOutcome:
    return InstallOutcome(
        result=PluginOperationResult(
            ok=False,
            cancelled=cancelled,
            output=output,
            error=error,
        ),
        verification=None,
        distribution_key=distribution_key,
    )


def install_plugin_request(
    request: PluginInstallRequest,
    distribution_name: str,
    *,
    preview: ResolutionPreview | None = None,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    env = detect_environment() if environment is None else environment
    key = plugin_api.normalize_distribution_name(distribution_name)
    if preview is None:
        try:
            preview = installer.resolve_install(request, env, cancellation=cancellation, emit=emit)
        except installer.PluginOperationError as exc:
            return _failed_outcome(str(exc), distribution_key=key, cancelled=exc.cancelled, output=exc.output)
    if preview.blocked_reasons:
        return _failed_outcome(preview.blocked_reasons[0], distribution_key=key)
    result = installer.install_plugin(request, env, cancellation=cancellation, emit=emit)
    if not result.ok:
        return InstallOutcome(result=result, verification=None, distribution_key=key)
    verified = verification.verify_installed_distribution(distribution_name, executable=env.executable)
    namespaces = tuple(
        sorted({namespace for analyzer in verified.analyzers for namespace in analyzer.settings_namespaces})
    )
    state.record_managed_installation(
        ManagedInstallation(
            distribution=distribution_name,
            distribution_key=key,
            source=request.as_source(),
            analyzers=verified.analyzers,
            settings_namespaces=namespaces,
        )
    )
    return InstallOutcome(result=result, verification=verified, distribution_key=key)


def install_directory_plugin(
    directory_path: str | Path,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    """Validate a local plugin source directory, read its name, and install it."""
    try:
        request = installer.validate_install_request("local-directory", str(directory_path))
        distribution_name = installer.directory_distribution_name(request.value)
    except installer.PluginOperationError as exc:
        return _failed_outcome(str(exc), cancelled=exc.cancelled, output=exc.output)
    return install_plugin_request(
        request,
        distribution_name,
        environment=environment,
        cancellation=cancellation,
        emit=emit,
    )


def install_git_plugin(
    url: str,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    """Resolve a Git plugin repository for its distribution name, then install it."""
    try:
        request = installer.validate_install_request("git", url)
        preview = installer.resolve_install(request, environment=environment, cancellation=cancellation, emit=emit)
    except installer.PluginOperationError as exc:
        return _failed_outcome(str(exc), cancelled=exc.cancelled, output=exc.output)
    if preview.blocked_reasons:
        return _failed_outcome(
            preview.blocked_reasons[0],
            distribution_key=plugin_api.normalize_distribution_name(preview.distribution),
        )
    return install_plugin_request(
        request,
        preview.distribution,
        preview=preview,
        environment=environment,
        cancellation=cancellation,
        emit=emit,
    )


def install_plugin_source(
    source: str | Path,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    """Install a plugin from a local source directory or a Git repository URL."""
    text = str(source).strip()
    if installer.normalize_git_source(text) is not None or "://" in text or text.casefold().startswith("git@"):
        return install_git_plugin(
            text,
            environment=environment,
            cancellation=cancellation,
            emit=emit,
        )
    return install_directory_plugin(
        text,
        environment=environment,
        cancellation=cancellation,
        emit=emit,
    )


def update_request_for(record: PluginRecord) -> PluginInstallRequest | None:
    """Return the package-index update request for a record, when applicable."""
    if record.source.kind != "package-index" or record.editable:
        return None
    return PluginInstallRequest(kind="package-index", value=record.distribution)


def preview_update(
    record: PluginRecord,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> ResolutionPreview:
    request = update_request_for(record)
    if request is None:
        raise installer.PluginOperationError(f"Plugin {record.distribution!r} cannot be updated automatically.")
    return installer.resolve_install(request, environment, cancellation=cancellation, emit=emit)


def update_plugin(
    record: PluginRecord,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> InstallOutcome:
    request = update_request_for(record)
    if request is None:
        return InstallOutcome(
            result=PluginOperationResult(
                ok=False,
                cancelled=False,
                output="",
                error=f"Plugin {record.distribution!r} cannot be updated automatically.",
            ),
            verification=None,
            distribution_key=record.distribution_key,
        )
    outcome = install_plugin_request(
        request,
        record.distribution,
        environment=environment,
        cancellation=cancellation,
        emit=emit,
    )
    return outcome


def remove_plugin_record(
    record: PluginRecord,
    *,
    environment: PluginEnvironment | None = None,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
    requirements: Mapping[str, tuple[str, ...]] | None = None,
) -> PluginOperationResult:
    result = installer.remove_plugin(
        record.distribution,
        environment,
        cancellation=cancellation,
        emit=emit,
        requirements=requirements,
    )
    if result.ok:
        state.remove_managed_installation(record.distribution_key)
    return result


def set_plugin_disabled(distribution_key: str, disabled: bool) -> PluginState:
    return state.set_distribution_disabled(distribution_key, disabled)


def check_updates(
    records: Iterable[PluginRecord],
    *,
    environment: PluginEnvironment | None = None,
    preview_fn: Callable[[PluginRecord], ResolutionPreview] | None = None,
) -> UpdateCheckOutcome:
    updates: list[tuple[str, str]] = []
    errors: list[str] = []
    for record in records:
        if record.source.kind != "package-index" or record.editable:
            continue
        try:
            preview = preview_fn(record) if preview_fn is not None else preview_update(record, environment=environment)
        except Exception as exc:  # noqa: BLE001 - one update check failure must not hide other plugins
            errors.append(f"{record.distribution}: {type(exc).__name__}: {exc}")
            continue
        if preview.version and installer.compare_versions(preview.version, record.version) > 0:
            updates.append((record.distribution_key, preview.version))
    return UpdateCheckOutcome(updates=tuple(updates), errors=tuple(errors))


__all__ = [
    "InstallOutcome",
    "UpdateCheckOutcome",
    "check_updates",
    "install_directory_plugin",
    "install_git_plugin",
    "install_plugin_request",
    "install_plugin_source",
    "preview_update",
    "remove_plugin_record",
    "set_plugin_disabled",
    "update_plugin",
    "update_request_for",
]
