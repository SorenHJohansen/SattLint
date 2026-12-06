# pyright: reportPrivateUsage=false
"""Textual layout snapshots for the settings views.

The minimum is a quarter of a 2560x1440 logical screen at the project's cell
size (120x40). The large-window snapshots pin the roomier desktop layout. A
missing control or an unequal settings lane fails the suite.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import tests.helpers.app_textual_support as support

#: The minimum supported terminal: a quarter of a 2560x1440 logical screen.
_MINIMUM_SIZE = (120, 40)
#: A large desktop window, used to pin the roomier lane layout.
_LARGE_SIZE = (140, 50)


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
    assert snap_compare(app, press=["ctrl+3"], terminal_size=_MINIMUM_SIZE)


def test_app_settings_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+4"], terminal_size=_MINIMUM_SIZE)


def test_configuration_settings_large_window(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+3"], terminal_size=_LARGE_SIZE)


def test_app_settings_large_window(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+4"], terminal_size=_LARGE_SIZE)


def test_app_settings_advanced_toggle(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+4"], terminal_size=_LARGE_SIZE, run_before=_show_advanced)


def test_configuration_settings_advanced_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+3"], terminal_size=_MINIMUM_SIZE, run_before=_show_advanced)


def test_configuration_settings_advanced_large_window(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+3"], terminal_size=_LARGE_SIZE, run_before=_show_advanced)


def test_app_settings_advanced_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()

    def _show_advanced(_pilot: object) -> None:
        app._toggle_advanced()

    assert snap_compare(app, press=["ctrl+4"], terminal_size=_MINIMUM_SIZE, run_before=_show_advanced)
