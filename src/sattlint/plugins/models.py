"""Typed records for plugin inventory, installation, and verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

type PluginStatus = Literal[
    "active",
    "disabled",
    "installed",
    "restart-required",
    "failed",
    "update-available",
]
type PluginSourceKind = Literal["package-index", "git", "wheel", "local-directory", "unknown"]


@dataclass(frozen=True, slots=True)
class PluginSource:
    """Where an installed analyzer plugin came from."""

    kind: PluginSourceKind = "unknown"
    value: str = ""
    requested: str = ""
    editable: bool = False


@dataclass(frozen=True, slots=True)
class PluginEntryPointInfo:
    """One ``sattlint.analyzers`` entry point owned by a distribution."""

    name: str
    value: str


@dataclass(frozen=True, slots=True)
class PluginAnalyzerInfo:
    """Analyzer metadata discovered by verification or the current registry."""

    key: str
    name: str
    category: str
    description: str
    scope: str
    version: str
    settings_namespaces: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PluginFailureInfo:
    """A plugin entry point that failed to load or register."""

    entry_point_name: str
    entry_point_value: str
    message: str


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """One external analyzer plugin distribution."""

    distribution: str
    distribution_key: str
    version: str
    summary: str
    location: str
    editable: bool
    source: PluginSource
    entry_points: tuple[PluginEntryPointInfo, ...]
    analyzers: tuple[PluginAnalyzerInfo, ...]
    settings_namespaces: tuple[str, ...]
    status: PluginStatus
    enabled: bool
    loaded: bool
    failure: str = ""
    update_version: str = ""


@dataclass(frozen=True, slots=True)
class PluginEnvironment:
    """The Python environment running SattLint and receiving plugin changes."""

    executable: str
    python_version: str
    site_packages: str
    environment_type: str
    install_supported: bool
    refusal_reason: str = ""


@dataclass(frozen=True, slots=True)
class PluginInstallRequest:
    """A validated plugin install request from the UI."""

    kind: PluginSourceKind
    value: str
    editable: bool = False

    def as_source(self) -> PluginSource:
        return PluginSource(
            kind=self.kind,
            value=self.value,
            requested=self.value if self.kind in {"git", "package-index"} else "",
            editable=self.editable,
        )


@dataclass(frozen=True, slots=True)
class ResolutionPreview:
    """What a source resolves to before the environment is modified."""

    distribution: str
    version: str
    source: PluginSource
    required_dependencies: tuple[str, ...] = ()
    satisfied_dependencies: tuple[str, ...] = ()
    install: tuple[str, ...] = ()
    upgrade: tuple[str, ...] = ()
    downgrade: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    blocked_reasons: tuple[str, ...] = ()

    @property
    def can_install(self) -> bool:
        return not self.blocked_reasons


@dataclass(frozen=True, slots=True)
class PluginOperationResult:
    """The result of one package-manager operation."""

    ok: bool
    cancelled: bool
    output: str
    error: str = ""
    changed_environment: bool = False


@dataclass(frozen=True, slots=True)
class PluginVerificationResult:
    """Entry-point verification output for one distribution."""

    ok: bool
    analyzers: tuple[PluginAnalyzerInfo, ...] = ()
    errors: tuple[str, ...] = ()
    output: str = ""


@dataclass(frozen=True, slots=True)
class ManagedInstallation:
    """A source and last verification record managed through SattLint."""

    distribution: str
    distribution_key: str
    source: PluginSource
    analyzers: tuple[PluginAnalyzerInfo, ...] = ()
    settings_namespaces: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PluginState:
    """User-level plugin state, stored outside projects and configuration."""

    disabled: frozenset[str] = frozenset()
    installations: tuple[ManagedInstallation, ...] = ()


__all__ = [
    "ManagedInstallation",
    "PluginAnalyzerInfo",
    "PluginEntryPointInfo",
    "PluginEnvironment",
    "PluginFailureInfo",
    "PluginInstallRequest",
    "PluginOperationResult",
    "PluginRecord",
    "PluginSource",
    "PluginSourceKind",
    "PluginState",
    "PluginStatus",
    "PluginVerificationResult",
    "ResolutionPreview",
]
