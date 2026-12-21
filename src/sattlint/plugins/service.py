"""High-level plugin management operations used by the UI."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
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


def _state_error_message(action: str, exc: OSError) -> str:
    return f"{action}: {type(exc).__name__}: {exc}"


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
    try:
        state.record_managed_installation(
            ManagedInstallation(
                distribution=distribution_name,
                distribution_key=key,
                source=request.as_source(),
                analyzers=verified.analyzers,
                settings_namespaces=namespaces,
            )
        )
    except OSError as exc:
        result = replace(
            result,
            state_error=_state_error_message(
                "Plugin was installed, but its management record could not be saved",
                exc,
            ),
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
        try:
            state.remove_managed_installation(record.distribution_key)
        except OSError as exc:
            result = replace(
                result,
                state_error=_state_error_message(
                    "Plugin was removed, but its management record could not be cleared",
                    exc,
                ),
            )
    return result


def set_plugin_disabled(
    distribution_key: str,
    disabled: bool,
    record: PluginRecord | None = None,
) -> PluginState:
    installation: ManagedInstallation | None = None
    if record is not None:
        normalized = plugin_api.normalize_distribution_name(distribution_key)
        record_key = plugin_api.normalize_distribution_name(record.distribution_key)
        if normalized and normalized == record_key:
            namespaces = record.settings_namespaces or tuple(
                sorted({namespace for analyzer in record.analyzers for namespace in analyzer.settings_namespaces})
            )
            installation = ManagedInstallation(
                distribution=record.distribution,
                distribution_key=record_key,
                source=record.source,
                analyzers=record.analyzers,
                settings_namespaces=namespaces,
            )
    return state.set_distribution_disabled(distribution_key, disabled, installation=installation)


__all__ = [
    "InstallOutcome",
    "install_directory_plugin",
    "install_git_plugin",
    "install_plugin_request",
    "install_plugin_source",
    "remove_plugin_record",
    "set_plugin_disabled",
]
