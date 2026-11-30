"""Change Review output path rules shared by the CLI and the review engine.

Resolving the directory needs only configuration values and the configuration
directory path. Keeping the rules here lets the headless CLI print the path
without importing the Change Review package.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from .paths import config_dir_location, get_change_review_dir_location
from .types import ConfigDict


def _review_output_dir_value(cfg: Mapping[str, object]) -> object:
    """Read ``review.output_dir`` from configuration data.

    Configuration files are untrusted input, so the section may be ``None`` and
    the value may not match the declared type even though the config contract
    says otherwise.
    """
    section = cfg.get("review")
    if not isinstance(section, dict):
        return ""
    return cast(dict[str, object], section).get("output_dir", "")


def configured_review_dir(cfg: ConfigDict) -> Path | None:
    """The configured review directory, or ``None`` when it is not usable.

    A relative value resolves against the user configuration directory, the
    same directory that holds the config file that set it, so the location does
    not depend on the working directory the UI or CLI happens to start in. A
    missing, empty, or non-directory value has no configured directory.
    """
    raw = _review_output_dir_value(cfg)
    if not isinstance(raw, (str, os.PathLike)):
        return None
    value = os.fsdecode(os.fspath(raw))
    if not value.strip():
        return None
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return config_dir_location() / path


def review_output_dir_location(cfg: ConfigDict) -> Path:
    """The configured Change Review output directory without creating it."""
    configured = configured_review_dir(cfg)
    return configured if configured is not None else get_change_review_dir_location()


def is_default_review_output_dir(path: Path) -> bool:
    """Whether *path* is the built-in Change Review directory.

    Only the directory the tool owns is kept owner-only. A directory chosen in
    configuration belongs to whoever configured it, so its mode is theirs to
    decide.
    """
    try:
        return path.expanduser().resolve() == get_change_review_dir_location().expanduser().resolve()
    except OSError:
        return False


__all__ = ["configured_review_dir", "is_default_review_output_dir", "review_output_dir_location"]
