# pyright: reportPrivateUsage=false
"""Textual layout snapshots for the settings views.

The snapshots pin the visible layout at quarter-screen and full-screen sizes so
a missing control or an unequal settings lane fails the suite.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import tests.helpers.app_textual_support as support


@pytest.fixture(autouse=True)
def _snapshot_project(tmp_path: Path) -> Iterator[None]:
    root = tmp_path / "projects"
    root.mkdir()
    support._test_project_root = root
    support._test_project_sequence = 0
    yield
    support._test_project_root = None
    support._test_project_sequence = 0


def test_configuration_settings_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+3"], terminal_size=(80, 24))


def test_app_settings_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+4"], terminal_size=(80, 24))


def test_configuration_settings_full_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+3"], terminal_size=(140, 50))


def test_app_settings_full_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+4"], terminal_size=(140, 50))


def test_app_settings_advanced_toggle(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+4"], terminal_size=(140, 50), run_before=_show_advanced)


def test_configuration_settings_advanced_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+3"], terminal_size=(80, 24), run_before=_show_advanced)


def test_configuration_settings_advanced_full_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+3"], terminal_size=(140, 50), run_before=_show_advanced)


def test_app_settings_advanced_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+4"], terminal_size=(80, 24), run_before=_show_advanced)
