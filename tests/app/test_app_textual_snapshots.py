# pyright: reportPrivateUsage=false
"""Textual layout snapshots for the settings views.

The minimum is a quarter of a 2560x1440 logical screen at the project's cell
size (120x40). The large-window snapshots pin the roomier desktop layout. A
missing control or an unequal settings lane fails the suite.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sattlint.ui._app_textual_setup_display as setup_display_module
import tests.helpers.app_textual_support as support

#: The minimum supported terminal: a quarter of a 2560x1440 logical screen.
_MINIMUM_SIZE = (120, 40)
#: A large desktop window, used to pin the roomier lane layout.
_LARGE_SIZE = (140, 50)


@pytest.fixture(autouse=True)
def _snapshot_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # The snapshots pin the rendered palette. NO_COLOR changes Rich's color
    # resolution in the session process, so hide it from snapshot rendering.
    monkeypatch.delenv("NO_COLOR", raising=False)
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


def test_results_empty_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+2"], terminal_size=_MINIMUM_SIZE)


def test_analyze_quarter_screen_with_loaded_project(snap_compare: Callable[..., bool]) -> None:
    app = support.make_textual_app(
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="timing",
                name="Timing",
                description="Scan-cycle timing hazards.",
                category="correctness",
                slow=True,
            ),
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                description="Detect incorrect state inference.",
                category="correctness",
            ),
        ]
    )

    def _select_analyzers(_pilot: object) -> None:
        app._analyze_selected_entry_ids = {"timing"}
        app._analyze_focused_entry_id = "timing"
        app._refresh_analyzer_detail()
        app._refresh_view()
        app._refresh_shell_state()

    assert snap_compare(app, press=["ctrl+1"], terminal_size=_MINIMUM_SIZE, run_before=_select_analyzers)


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


def _start_busy_job(app: Any, *, started_at: float) -> None:
    app._busy = True
    app._active_job_label = "Run selected analyzers"
    app._active_job_started_at = started_at
    app._reset_analysis_progress()
    app._refresh_view()
    app._refresh_shell_state()


def _freeze_job_clock(monkeypatch: pytest.MonkeyPatch, fixed: float) -> None:
    monkeypatch.setattr(
        setup_display_module,
        "time",
        SimpleNamespace(monotonic=lambda: fixed),
    )


def test_busy_configuration_settings_quarter_screen(
    snap_compare: Callable[..., bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = 1000.0
    _freeze_job_clock(monkeypatch, fixed)
    app = support.make_textual_app()

    def _start(_pilot: object) -> None:
        _start_busy_job(app, started_at=fixed - 30)

    assert snap_compare(app, press=["ctrl+3"], terminal_size=_MINIMUM_SIZE, run_before=_start)


def test_busy_configuration_settings_large_window(
    snap_compare: Callable[..., bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = 1000.0
    _freeze_job_clock(monkeypatch, fixed)
    app = support.make_textual_app()

    def _start(_pilot: object) -> None:
        _start_busy_job(app, started_at=fixed - 30)

    assert snap_compare(app, press=["ctrl+3"], terminal_size=_LARGE_SIZE, run_before=_start)


def test_plugins_view_quarter_screen(
    snap_compare: Callable[..., bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sattlint.ui._app_textual_plugins as plugins_ui  # noqa: PLC0415
    from sattlint.plugins.models import (  # noqa: PLC0415
        PluginAnalyzerInfo,
        PluginEntryPointInfo,
        PluginRecord,
        PluginSource,
    )

    record = PluginRecord(
        distribution="Fixture-Plugin",
        distribution_key="fixture-plugin",
        version="1.2.0",
        summary="Fixture analyzers.",
        location="/venv/lib/python3.13/site-packages",
        editable=False,
        source=PluginSource(kind="package-index", value="fixture-plugin"),
        entry_points=(PluginEntryPointInfo(name="checks", value="fixture:register"),),
        analyzers=(
            PluginAnalyzerInfo(
                key="fixture-check",
                name="Fixture check",
                category="heuristic",
                description="Checks fixture conventions.",
                scope="per-target",
                version="1.2.0",
                settings_namespaces=("fixture-plugin",),
            ),
        ),
        settings_namespaces=("fixture-plugin",),
        status="active",
        enabled=True,
        loaded=True,
    )

    def _inventory(**_kwargs: object) -> tuple[PluginRecord, ...]:
        return (record,)

    monkeypatch.setattr(plugins_ui, "build_inventory", _inventory)
    app = support.make_textual_app()
    assert snap_compare(app, press=["ctrl+6"], terminal_size=_MINIMUM_SIZE)


def test_plugin_install_modal_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    import sattlint.ui._app_textual_plugins as plugins_ui  # noqa: PLC0415

    app = support.make_textual_app()
    modal = plugins_ui._PluginInstallModal()

    def _open_modal(_pilot: object) -> None:
        app.push_screen(modal)

    assert snap_compare(app, press=["ctrl+6"], terminal_size=_MINIMUM_SIZE, run_before=_open_modal)


def test_plugin_result_modal_success_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    import sattlint.ui._app_textual_plugins as plugins_ui  # noqa: PLC0415

    app = support.make_textual_app()
    modal = plugins_ui._PluginResultModal(
        title="Plugin installed",
        ok=True,
        message=(
            "Contributed analyzers: fixture-check, fixture-style.\nRestart SattLint before running another analysis."
        ),
        output=(
            "Resolved 1 package in 4ms\n"
            "Installed 1 package in 7ms\n"
            " + Fixture-Plugin==1.2.0 (from file:///workspace/fixture-plugin)"
        ),
    )

    def _open_modal(_pilot: object) -> None:
        app.push_screen(modal)

    assert snap_compare(app, press=["ctrl+6"], terminal_size=_MINIMUM_SIZE, run_before=_open_modal)


def test_plugin_result_modal_failure_quarter_screen(snap_compare: Callable[..., bool]) -> None:
    import sattlint.ui._app_textual_plugins as plugins_ui  # noqa: PLC0415

    app = support.make_textual_app()
    modal = plugins_ui._PluginResultModal(
        title="Installation failed",
        ok=False,
        message="Dependency resolution failed. Check the installer output below.",
        output=(
            "Resolved 1 package in 4ms\n"
            "error: Failed to parse `/workspace/fixture-plugin/pyproject.toml`\n"
            "  Caused by: TOML parse error at line 3, column 1\n"
            "  |\n"
            "3 | [project\n"
            "  | ^"
        ),
    )

    def _open_modal(_pilot: object) -> None:
        app.push_screen(modal)

    assert snap_compare(app, press=["ctrl+6"], terminal_size=_MINIMUM_SIZE, run_before=_open_modal)
