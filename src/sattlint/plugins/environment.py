"""Inspect the Python environment that plugin operations may modify."""

from __future__ import annotations

import os
import platform
import sys
import sysconfig
from collections.abc import Mapping
from pathlib import Path

from .models import PluginEnvironment

_SYSTEM_REFUSAL = (
    "SattLint is running from a system or base Python interpreter that must not be modified. "
    "Run SattLint from a virtual environment, a uv tool installation, or pipx instead."
)
_EXTERNALLY_MANAGED_REFUSAL = (
    "This Python environment is externally managed under PEP 668 and must not be modified. "
    "Run SattLint from a virtual environment, a uv tool installation, or pipx instead."
)


def detect_environment(
    *,
    executable: str | None = None,
    prefix: str | Path | None = None,
    base_prefix: str | Path | None = None,
    stdlib_dir: str | Path | None = None,
    site_packages: str | Path | None = None,
    python_version: str | None = None,
    env: Mapping[str, str] | None = None,
) -> PluginEnvironment:
    """Describe the active interpreter and whether plugin changes are allowed."""
    resolved_executable = sys.executable if executable is None else executable
    prefix_path = Path(sys.prefix if prefix is None else prefix)
    base_path = Path(sys.base_prefix if base_prefix is None else base_prefix)
    stdlib_path = Path(sysconfig.get_path("stdlib") or prefix_path) if stdlib_dir is None else Path(stdlib_dir)
    site = str(site_packages if site_packages is not None else (sysconfig.get_path("purelib") or ""))
    environment = os.environ if env is None else env
    in_virtualenv = prefix_path != base_path
    # PEP 668 protects the system interpreter, not a virtual environment
    # created from it. A venv shares the base stdlib path where distributions
    # such as Arch and Debian place EXTERNALLY-MANAGED, so only inspect the
    # marker for a non-virtual system interpreter.
    externally_managed = not in_virtualenv and (stdlib_path / "EXTERNALLY-MANAGED").is_file()
    prefix_text = prefix_path.as_posix()
    if not in_virtualenv:
        environment_type = "system"
    elif "pipx" in prefix_text:
        environment_type = "pipx"
    elif environment.get("UV_TOOL_DIR") or "/uv/tools/" in prefix_text or prefix_text.endswith("/uv/tools"):
        environment_type = "uv tool"
    else:
        environment_type = "virtual environment"
    install_supported = in_virtualenv
    refusal = "" if in_virtualenv else _EXTERNALLY_MANAGED_REFUSAL if externally_managed else _SYSTEM_REFUSAL
    return PluginEnvironment(
        executable=resolved_executable,
        python_version=platform.python_version() if python_version is None else python_version,
        site_packages=site,
        environment_type=environment_type,
        install_supported=install_supported,
        refusal_reason=refusal,
    )


def installed_requirements() -> dict[str, tuple[str, ...]]:
    """Requirement names declared by every installed distribution, keyed by canonical name."""
    from importlib import metadata  # noqa: PLC0415 - keeps module import light

    from ..analyzers.plugin import normalize_distribution_name  # noqa: PLC0415

    requirements: dict[str, tuple[str, ...]] = {}
    for distribution in metadata.distributions():
        name = distribution.metadata.get("Name") or ""
        key = normalize_distribution_name(str(name))
        if not key:
            continue
        requirements[key] = tuple(str(item) for item in distribution.requires or ())
    return requirements


__all__ = ["detect_environment", "installed_requirements"]
