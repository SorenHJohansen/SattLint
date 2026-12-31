"""Shared fixtures for the Textual app tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from sattlint.cli import startup as app_startup

pytest_plugins = ["tests.app._snapshot_compare"]


@pytest.fixture
def noop_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep terminal clears and pauses out of the app test output."""
    monkeypatch.setattr(app_startup, "clear_screen", lambda: None)
    monkeypatch.setattr(app_startup, "pause", lambda: None)


@pytest.fixture(autouse=True)
def _isolate_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run each app test inside its own directory.

    Several tests hand the analysis paths a relative cache root; without this
    they create ``cache-dir`` style directories inside the checkout.
    """
    monkeypatch.chdir(tmp_path)
    yield


@pytest.fixture(autouse=True)
def _isolate_managed_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the managed configuration folder inside the test temp directory.

    The Open Configuration menu state is derived from this folder. Leaving it at
    the real user configuration path would make the shell tests and snapshots
    depend on the developer's saved configurations.
    """
    managed = tmp_path / "managed-projects"
    managed.mkdir()
    (managed / "example.slproj").write_text("", encoding="utf-8")
    monkeypatch.setattr("sattlint.config.paths.get_projects_dir", lambda: managed)
    yield
