"""The user directories ignore an XDG value that cannot be an absolute base.

``XDG_CACHE_HOME`` and ``XDG_CONFIG_HOME`` are defined as absolute paths. An
empty or relative value used to be taken as written, so the cache and the config
directory landed under the current working directory instead of the home
default. The platform default now applies whenever the value is unusable.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.config import paths as config_paths

#: Captured before the autouse cache-isolation fixture replaces the resolver.
_REAL_CACHE_DIR_LOCATION = cache_module.cache_dir_location

_RESOLVERS: list[tuple[Callable[[], Path], str]] = [
    (_REAL_CACHE_DIR_LOCATION, "XDG_CACHE_HOME"),
    (config_paths.config_dir_location, "XDG_CONFIG_HOME"),
]

#: The directory each resolver appends to the base, per platform.
_CACHE_SUFFIX = Path("sattlint") / "cache" if os.name == "nt" else Path("sattlint")

#: Bump the resolver, its variable, and the suffix it appends to the base.
_HONORED: list[tuple[Callable[[], Path], str, Path]] = [
    (_REAL_CACHE_DIR_LOCATION, "XDG_CACHE_HOME", _CACHE_SUFFIX),
    (config_paths.config_dir_location, "XDG_CONFIG_HOME", Path("sattlint")),
]


def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point ``Path.home()`` at a temporary directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def test_an_empty_env_value_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATTLINT_TEST_BASE", "")

    assert config_paths.absolute_env_dir("SATTLINT_TEST_BASE") is None


@pytest.mark.parametrize("value", ["   ", "relative/base", "./relative"])
def test_a_relative_env_value_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SATTLINT_TEST_BASE", value)

    assert config_paths.absolute_env_dir("SATTLINT_TEST_BASE") is None


def test_an_absolute_env_value_is_honored(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    absolute = tmp_path / "base"
    monkeypatch.setenv("SATTLINT_TEST_BASE", str(absolute))

    assert config_paths.absolute_env_dir("SATTLINT_TEST_BASE") == absolute


@pytest.mark.skipif(os.name == "nt", reason="the XDG variables are POSIX")
def test_both_xdg_variables_empty_land_under_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = _home(monkeypatch, tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    monkeypatch.setenv("XDG_CONFIG_HOME", "")

    for resolver, _variable in _RESOLVERS:
        resolved = resolver()
        assert resolved.is_absolute()
        assert resolved.is_relative_to(home)


@pytest.mark.skipif(os.name == "nt", reason="the XDG variables are POSIX")
@pytest.mark.parametrize("value", ["", "   ", "relative/base"])
@pytest.mark.parametrize(("resolver", "variable"), _RESOLVERS)
def test_an_unusable_xdg_value_uses_the_home_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, resolver: Callable[[], Path], variable: str, value: str
) -> None:
    home = _home(monkeypatch, tmp_path)
    monkeypatch.setenv(variable, value)

    resolved = resolver()

    assert resolved.is_absolute()
    assert resolved.is_relative_to(home)


@pytest.mark.skipif(os.name == "nt", reason="the XDG variables are POSIX")
@pytest.mark.parametrize(("resolver", "variable", "suffix"), _HONORED)
def test_an_absolute_xdg_value_is_honored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    resolver: Callable[[], Path],
    variable: str,
    suffix: Path,
) -> None:
    base = tmp_path / "xdg-base"
    monkeypatch.setenv(variable, str(base))

    assert resolver() == base / suffix


def test_get_change_review_dir_creates_the_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "review"
    monkeypatch.setattr(config_paths, "get_change_review_dir_location", lambda: target)

    assert config_paths.get_change_review_dir() == target
    assert target.is_dir()


def test_get_projects_dir_creates_the_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_dir = tmp_path / "config"
    monkeypatch.setattr(config_paths, "get_config_dir", lambda: config_dir)

    projects = config_paths.get_projects_dir()

    assert projects == config_dir / "projects"
    assert projects.is_dir()
