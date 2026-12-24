# pyright: reportPrivateUsage=false

"""Shared helpers and fixtures for the Textual shell tests."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from rich.color import Color
from textual.css.query import NoMatches, WrongType
from textual.widget import Widget
from textual.widgets import Button

from sattlint import ui as app_textual
from sattlint.config.types import ConfigDict
from sattlint.project.io import init_project

#: The smallest supported terminal: a quarter of a 2560x1440 logical screen at
#: the project's cell size. Smaller sizes are unsupported.
MINIMUM_TERMINAL_SIZE = (120, 40)


def typed_cfg(value: Mapping[str, object]) -> ConfigDict:
    """View a partial test config table as the typed config the app consumes."""
    return cast(ConfigDict, value)


def query_any_screen(app_instance: app_textual.SattLintTextualApp, selector: str) -> Any:
    """Query a widget on the app or on any screen currently stacked above it.

    The return stays dynamic because callers read widget-specific attributes
    such as ``renderable`` on the widget their selector names.
    """
    try:
        return app_instance.query_one(selector)
    except (NoMatches, WrongType) as exc:
        last_error: BaseException = exc

    for screen in reversed(app_instance.screen_stack):
        try:
            return screen.query_one(selector)
        except (NoMatches, WrongType) as exc:
            last_error = exc

    raise last_error


def _accept_all_rows(_y: int) -> bool:
    return True


def screen_row_bgcolors(app_instance: app_textual.SattLintTextualApp, row: int) -> list[Color]:
    screen = app_instance.screen
    chops = screen._compositor._render_chops(screen.size.region, _accept_all_rows)
    colors: list[Color] = []
    for strip in chops[row].values():
        for segment in strip:
            if segment.style is not None and segment.style.bgcolor is not None:
                colors.append(segment.style.bgcolor)
    return colors


def widget_text_lines(widget: Widget) -> int | None:
    renderable = getattr(widget, "renderable", None)
    if renderable is None:
        return None
    return len(str(renderable).splitlines())


def assert_scroll_content_reachable(widget: Widget, *, text_lines: int | None = None) -> None:
    """Assert a scrollable widget's content is fully reachable (not silently clipped)."""
    if text_lines is None:
        text_lines = widget_text_lines(widget)
    content_height = text_lines if text_lines is not None else widget.virtual_size.height
    overflow = content_height - widget.region.height
    assert widget.max_scroll_y >= overflow, (
        f"{widget.id} ({type(widget).__name__}): {overflow} rows of content are unreachable "
        f"(region={widget.region.height}, max_scroll_y={widget.max_scroll_y}, content={content_height})"
    )
    if overflow > 0:
        assert widget.max_scroll_y > 0, f"{widget.id} ({type(widget).__name__}): content overflows but has no scrollbar"


def assert_no_content_clipped_outside_visible_area(app_instance: app_textual.SattLintTextualApp) -> None:
    offenders: list[str] = []
    for widget in app_instance.screen.query("*"):
        overflow = getattr(widget.styles, "overflow_y", "visible")
        if overflow not in ("auto", "scroll"):
            continue
        if widget.region.width <= 0 or widget.region.height <= 0:
            continue
        try:
            assert_scroll_content_reachable(widget)
        except AssertionError as exc:
            offenders.append(str(exc))
    assert not offenders, "Content is clipped outside the visible area:\n" + "\n".join(offenders)


def assert_no_content_clipped_horizontally(app_instance: app_textual.SattLintTextualApp) -> None:
    """Assert no visible widget is clipped by an ancestor that cannot scroll to it."""
    offenders: list[str] = []
    for widget in app_instance.screen.query("*"):
        region = widget.region
        if region.width <= 0 or region.height <= 0:
            continue
        for ancestor in widget.ancestors:
            if not isinstance(ancestor, Widget):
                continue
            content_region = ancestor.content_region
            if content_region.width <= 0:
                continue
            overflow_x = getattr(ancestor.styles, "overflow_x", "visible")
            if overflow_x in ("auto", "scroll"):
                # A horizontally scrolling ancestor can hide the widget; its
                # scroll range must reach the part that sticks out to the right.
                overflow = region.right - content_region.right
                if overflow <= 0 or ancestor.max_scroll_x >= overflow:
                    continue
                offenders.append(
                    f"{widget!r} region={region} overflows scrolling ancestor "
                    f"{ancestor!r} content_region={content_region} "
                    f"(need max_scroll_x>={overflow}, have {ancestor.max_scroll_x})"
                )
            else:
                if region.x >= content_region.x and region.right <= content_region.right:
                    continue
                offenders.append(
                    f"{widget!r} region={region} is clipped by non-scrolling ancestor "
                    f"{ancestor!r} content_region={content_region}"
                )
    assert not offenders, "Widgets are clipped horizontally:\n" + "\n".join(offenders)


def assert_button_labels_not_wrapped(app_instance: app_textual.SattLintTextualApp) -> None:
    """Assert every visible button renders its label on one line."""
    offenders: list[str] = []
    for button in app_instance.screen.query(Button):
        if not button.visible or button.region.width <= 0 or button.region.height <= 0:
            continue
        content_width = button.content_region.width
        if content_width <= 0:
            continue
        content_height = button.get_content_height(button.container_size, button.size, content_width)
        if content_height > 1:
            offenders.append(
                f"{button!r} label={str(button.label)!r} wraps to {content_height} rows at content width {content_width}"
            )
    assert not offenders, "Button labels wrap onto more than one line:\n" + "\n".join(offenders)


_test_project_root: Path | None = None
_test_project_sequence = 0


def attach_test_project(app_instance: app_textual.SattLintTextualApp) -> None:
    global _test_project_sequence
    if _test_project_root is None:
        raise RuntimeError("the per-test project root fixture is not active")
    _test_project_sequence += 1
    project_dir = _test_project_root / f"project-{_test_project_sequence}"
    app_instance._project = init_project(project_dir / ".slproj")
    app_instance._project_path = app_instance._project.path


def make_textual_app(
    *,
    cfg: Mapping[str, object] | None = None,
    analysis_handlers: dict[str, Callable[..., object]] | None = None,
    get_enabled_analyzers_fn: Any | None = None,
    refresh_ast_cache_fn: Callable[..., bool] | None = None,
    probe_report_cache_fn: Callable[..., bool] | None = None,
    prewarm_report_cache_fn: Callable[..., bool] | None = None,
    save_config_fn: Callable[[Path, ConfigDict], None] | None = None,
    project: bool = True,
) -> Any:
    """Build the Textual shell with inert defaults for the collaborators it needs.

    The concrete app satisfies the shell host protocols structurally at
    runtime, but Pyright cannot prove the cross-mixin protocol cycle through
    the factory, so the return stays the dynamic test surface.
    """

    def _summarize_targets(_cfg: object) -> str:
        return "targets"

    def _help_text(_cfg: object) -> str:
        return "Help text"

    def _save_config(_path: Path, _cfg: object) -> None:
        return None

    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg(cfg if cfg is not None else {"analyzed_programs_and_libraries": ["TargetA"]}),
        summarize_targets_fn=_summarize_targets,
        get_help_text_fn=_help_text,
        save_config_fn=save_config_fn or _save_config,
        config_path=None,
        quit_app_error=RuntimeError,
        analysis_handlers=analysis_handlers,
        get_enabled_analyzers_fn=get_enabled_analyzers_fn,
        refresh_ast_cache_fn=refresh_ast_cache_fn,
        probe_report_cache_fn=probe_report_cache_fn,
        prewarm_report_cache_fn=prewarm_report_cache_fn,
    )
    if project:
        attach_test_project(app_instance)
    return app_instance


@pytest.fixture(autouse=True)
def isolate_app_config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Redirect the user config path to a temp file for these app tests.

    App settings are saved automatically on change; without this, the tests
    would read and write the real ``~/.config/sattlint/config.toml``.
    """
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr("sattlint.config.paths.get_config_path", lambda: config_path)
    yield


@pytest.fixture(autouse=True)
def isolate_textual_projects(tmp_path: Path) -> Iterator[None]:
    """Keep every throwaway project inside the test's own ``tmp_path``.

    The app factory attaches a real ``.slproj`` project; creating it in the
    shared temp area left one directory per app on every run.
    """
    global _test_project_root, _test_project_sequence
    root = tmp_path / "projects"
    root.mkdir()
    _test_project_root = root
    _test_project_sequence = 0
    yield
    _test_project_root = None
    _test_project_sequence = 0
