# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Analyzer selection and the Analyze view."""

from __future__ import annotations

import asyncio
import gc
import weakref
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from rich.segment import Segment
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.strip import Strip
from textual.widgets import Button, SelectionList
from textual.widgets.option_list import OptionDoesNotExist

from sattlint import ui as app_textual
from sattlint.project.io import init_project, load_project, save_project
from sattlint.project.targets import TargetScan
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_analyze as app_textual_analyze_module
from sattlint.ui._app_textual_shared import _CompatStatic
from tests.helpers.app_textual_support import (
    MINIMUM_TERMINAL_SIZE,
    assert_button_labels_not_wrapped,
    assert_no_content_clipped_horizontally,
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_analyzer_selection_list_keeps_a_strip_too_short_for_a_toggle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selection_list = app_textual_analyze_module._AnalyzerSelectionList(("Alpha", "alpha", False))
    short = Strip([Segment("a"), Segment("b")], 2)
    monkeypatch.setattr(SelectionList, "render_line", lambda _self, _y: short)

    rendered = app_textual_analyze_module._AnalyzerSelectionList.render_line(selection_list, 0)

    assert [segment.text for segment in rendered] == ["a", "b"]
    assert rendered.cell_length == 2


def test_analyzer_detail_ignores_a_missing_widget(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()

    def _missing(*_args: object, **_kwargs: object) -> object:
        raise NoMatches("missing widget")

    monkeypatch.setattr(app_textual_analyze_module, "_query_required", _missing)

    app_instance._refresh_analyzer_detail()
    app_instance._show_analyzer_detail_placeholder()

    assert app_instance._analyze_help_entry_id is None


def test_textual_analyze_warns_when_no_targets_are_configured() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            warning = app_instance.query_one("#analyze-targets-warning", _CompatStatic)
            assert warning.has_class("is-hidden") is False
            assert "No analysis targets are configured" in str(warning.renderable)

            app_instance._cfg["analyzed_programs_and_libraries"] = ["TargetA"]
            app_instance._refresh_view()
            await pilot.pause()

            assert warning.has_class("is-hidden") is True

    asyncio.run(_run())


def test_textual_analyze_target_warning_missing_widget_is_ignored() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await app_instance.query_one("#analyze-targets-warning").remove()

            app_instance._refresh_analyze_target_warning()

            assert len(app_instance.query("#analyze-targets-warning")) == 0

    asyncio.run(_run())


def test_textual_analyze_hides_no_targets_warning_without_a_configuration() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        async with app_instance.run_test() as pilot:
            await pilot.pause()
            warning = app_instance.query_one("#analyze-targets-warning", _CompatStatic)

            assert warning.has_class("is-hidden") is True

    asyncio.run(_run())


def test_textual_select_all_analyzers_selects_all_visible() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented out code", description="", category="code-quality"),
                SimpleNamespace(
                    key="timing", name="Timing", description="Scan-cycle timing hazards.", category="correctness"
                ),
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-select-all")))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"comment-code", "timing"}
            selection_list = app_instance.query_one("#analyze-section-analyzers")
            assert set(selection_list.selected) == {"comment-code", "timing"}
            assert app_instance.query_one("#analyze-run-selected").disabled is False

    asyncio.run(_run())


def test_textual_select_all_analyzers_is_noop_without_analyzers() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-select-all")))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()
            status_text = str(app_instance.query_one("#status-message").renderable)
            assert "No analyzers are available to select" in status_text

    asyncio.run(_run())


def test_textual_startup_focuses_analyzer_list_when_project_loaded() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented out code", description="", category="code-quality"),
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            focused = getattr(app_instance, "focused", None)
            assert focused is not None
            assert getattr(focused, "id", None) == "analyze-section-analyzers"

    asyncio.run(_run())


def test_textual_analyze_view_shows_analyzer_controls() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            workspace_host = app_instance.query_one("#workspace-host")
            view_title = app_instance.query_one("#view-title")
            view_host = app_instance.query_one("#view-host")
            output_pane = app_instance.query_one("#output-pane")
            output_widget = app_instance.query_one("#output")
            analyze_left = app_instance.query_one("#analyze-browser-left")

            assert app_instance._active_view == "analyze"
            assert workspace_host.has_class("analyze-split")
            assert workspace_host.has_class("no-output") is False
            assert str(view_title.renderable) == "Analyze"
            assert view_title.region.bottom <= view_host.region.y
            assert view_host.size.height > 0
            assert output_pane.size.height > 0
            assert output_widget.size.height > 0
            assert analyze_left.size.height > 0
            assert output_pane.region.x > app_instance.query_one("#analyze-browser").region.x
            assert output_pane.region.width > 0
            assert getattr(output_widget, "read_only", False) is True
            assert "Welcome to SattLint." in getattr(output_widget, "text", "")
            assert app_instance.query_one("#analyze-actions-primary").has_class("is-hidden") is False
            assert app_instance.query_one("#analyze-browser").has_class("is-hidden") is False
            assert app_instance.query_one("#view-side-actions") is not None
            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", False) is True
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", False) is True
            assert (
                str(app_instance.query_one("#view-note").renderable)
                == "No analysis targets are configured yet. Add one in Configuration Settings first."
            )
            assert len(list(app_instance.query("#analyze-section-top-level"))) == 0
            assert len(list(app_instance.query("#analyze-section-variable-suite"))) == 0
            assert str(app_instance.query_one("#output-title").renderable) == "Run log"

            detail = app_instance.query_one("#analyze-detail", _CompatStatic)
            assert "Select an analyzer to see what it reports." in str(detail.renderable)

    asyncio.run(_run())


def test_textual_analyze_view_keeps_analyzer_panes_visible_on_minimum_terminal() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.pause()

            analyze_left = app_instance.query_one("#analyze-browser-left")
            output_widget = app_instance.query_one("#output")

            assert analyze_left.size.height >= 2
            assert output_widget.size.height > 0

    asyncio.run(_run())


def test_textual_analyze_selection_list_has_usable_height_at_minimum_terminal() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key=f"analyzer-{index}",
                    name=f"Analyzer {index}",
                    description=f"Description {index}",
                    category="correctness",
                )
                for index in range(12)
            ],
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            detail = app_instance.query_one("#analyze-detail")

            assert analyzers_list.option_count == 12
            assert analyzers_list.size.height >= 4
            assert detail.size.height > 0

    asyncio.run(_run())


def test_textual_analyze_header_buttons_fit_without_clipping() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing"),
                _analyzer_spec("state-inference", name="State inference"),
            ],
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()

            action_row = app_instance.query_one("#analyze-list-actions")
            assert action_row.has_class("is-hidden") is False
            assert action_row.region.height > 0
            assert app_instance.query_one("#analyze-select-all", Button).region.width > 0
            assert app_instance.query_one("#analyze-clear-selection", Button).region.width > 0
            assert len(list(app_instance.query("#analyze-save-selection"))) == 0

            assert_no_content_clipped_horizontally(app_instance)
            assert_button_labels_not_wrapped(app_instance)

    asyncio.run(_run())


def test_textual_analyze_marks_slow_analyzers_without_changing_selection_or_layout() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec(
                    "variables",
                    name="Variable issues",
                    description="Checks variables.",
                    category="correctness",
                    slow=True,
                ),
                _analyzer_spec("sfc", name="SFC checks", description="Checks sequences.", category="correctness"),
            ],
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            labels = [str(option.prompt) for option in selection_list.options]
            assert "Variable issues (slow)" in labels
            assert "SFC checks" in labels
            assert list(selection_list.selected) == []

            app_instance._analyze_focused_entry_id = "variables"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Slow: yes" in detail_text
            assert_no_content_clipped_horizontally(app_instance)
            assert_button_labels_not_wrapped(app_instance)

            app_instance._analyze_focused_entry_id = "sfc"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()
            assert "Slow:" not in str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)

            selection_list.select("variables")
            app_instance._sync_analyze_selection_from_selection_list(selection_list)
            assert app_instance._analyze_selected_entry_ids == {"variables"}
            assert selection_list.option_count == 2

    asyncio.run(_run())


def test_textual_analyze_selection_styles_hide_unselected_marker_and_highlight_current_row() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                )
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            option_style = selection_list.get_component_rich_style("option-list--option")
            option_highlighted_style = selection_list.get_component_rich_style("option-list--option-highlighted")
            unselected_button_style = selection_list.get_component_rich_style("selection-list--button")
            highlighted_button_style = selection_list.get_component_rich_style("selection-list--button-highlighted")
            selected_button_style = selection_list.get_component_rich_style("selection-list--button-selected")
            selected_highlighted_button_style = selection_list.get_component_rich_style(
                "selection-list--button-selected-highlighted"
            )

            assert unselected_button_style.color is not None
            assert unselected_button_style.bgcolor is not None
            assert highlighted_button_style.color is not None
            assert highlighted_button_style.bgcolor is not None
            assert option_style.color is not None
            assert option_style.bgcolor is not None
            assert option_highlighted_style.color is not None
            assert option_highlighted_style.bgcolor is not None
            assert selected_button_style.color is not None
            assert selected_button_style.bgcolor is not None
            assert selected_highlighted_button_style.color is not None
            assert selected_highlighted_button_style.bgcolor is not None

            assert unselected_button_style.color.triplet == option_style.bgcolor.triplet
            assert unselected_button_style.bgcolor.triplet == option_style.bgcolor.triplet
            assert highlighted_button_style.color.triplet == option_highlighted_style.bgcolor.triplet
            assert highlighted_button_style.bgcolor.triplet == option_highlighted_style.bgcolor.triplet
            assert selected_button_style.color.triplet == option_style.color.triplet
            assert selected_button_style.bgcolor.triplet == option_style.bgcolor.triplet
            assert selected_highlighted_button_style.color.triplet == option_style.color.triplet
            assert selected_highlighted_button_style.bgcolor.triplet == option_highlighted_style.bgcolor.triplet
            assert option_highlighted_style.color.triplet == option_style.color.triplet
            assert option_highlighted_style.bgcolor.triplet != option_style.bgcolor.triplet

    asyncio.run(_run())


def test_textual_analyze_scrollbars_use_theme_colors() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key=f"analyzer-{index}",
                    name=f"Analyzer {index}",
                    description="Checks fixture conventions.",
                    category="correctness",
                )
                for index in range(30)
            ],
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()
            for selector in (
                "#analyze-browser",
                "#analyze-browser-left",
                "#analyze-list-host",
                "#analyze-section-analyzers",
                "#analyze-detail-scroll",
                "#output",
            ):
                widget = app_instance.query_one(selector)
                assert widget.styles.scrollbar_background.hex == "#B9D9DF", selector
                assert widget.styles.scrollbar_color.hex == "#58787E", selector

    asyncio.run(_run())


def test_textual_analyze_marks_only_selected_analyzers() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented-out code", description="", category="code-quality"),
                SimpleNamespace(key="timing", name="Timing", description="", category="correctness"),
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._apply_loaded_project(app_instance._project)
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            selection_list.select("timing")
            await pilot.pause()

            def button_glyph(value: str) -> str:
                index = next(i for i, option in enumerate(selection_list.options) if option.value == value)
                return list(selection_list.render_line(index))[1].text

            assert button_glyph("timing") == "✓"
            assert button_glyph("comment-code") == " "

    asyncio.run(_run())


def test_textual_analyze_renders_single_section_and_detail() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="timing",
                    name="Timing",
                    description="Scan-cycle timing hazards",
                    category="correctness",
                ),
            ],
            analysis_handlers={"_run_checks": lambda _cfg, _selected_keys: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            assert len(list(app_instance.query("#analyze-section-top-level"))) == 0
            assert len(list(app_instance.query("#analyze-section-variable-suite"))) == 0
            assert len(list(app_instance.query("#analyze-section-investigation"))) == 0
            assert app_instance.query_one("#analyze-section-analyzers") is not None
            assert len(list(app_instance.query("#analyze-section-catalog-issue-checks"))) == 0
            assert len(list(app_instance.query("#analyze-section-catalog-analyzers"))) == 0
            assert "timing" in app_instance._analyzer_entry_ids()

            app_instance._analyze_focused_entry_id = "timing"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Analyzer: Timing" in detail_text
            assert "Description: Scan-cycle timing hazards" in detail_text
            assert "Analyzer: Timing" not in getattr(app_instance.query_one("#output"), "text", "")

    asyncio.run(_run())


def test_textual_analyze_selection_updates_summary_and_enables_run() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="timing",
                    name="Timing",
                    description="Scan-cycle timing hazards",
                    category="correctness",
                ),
                SimpleNamespace(
                    key="state-inference",
                    name="State inference",
                    description="Detect incorrect state inference.",
                    category="correctness",
                ),
            ],
            analysis_handlers={"_run_checks": lambda _cfg, _selected_keys: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")

            analyzers_list.select("timing")
            analyzers_list.select("state-inference")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            await pilot.pause()

            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Analyzer:" in detail_text
            assert "Description:" in detail_text
            assert getattr(app_instance.query_one("#analyze-run-selected"), "disabled", True) is False

    asyncio.run(_run())


def test_textual_analyze_clear_selection_resets_analyze_state() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                ),
            ],
            analysis_handlers={"run_checks_result": lambda _cfg: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("comment-code")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"comment-code"}
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", True) is False

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-selection")))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()
            assert getattr(app_instance.query_one("#analyze-clear-selection"), "disabled", False) is True

    asyncio.run(_run())


def test_textual_analyze_clear_selection_after_manual_toggle_resets_list_and_detail() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="timing", name="Timing", description="Scan-cycle hazards.", category="correctness"),
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            app_instance._project.data["analyzers"] = ["timing"]
            app_instance._apply_loaded_project(app_instance._project)
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            assert list(analyzers_list.selected) == ["timing"]

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-selection")))
            await pilot.pause()
            assert list(analyzers_list.selected) == []

            analyzers_list.select("timing")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            await pilot.pause()
            assert app_instance._analyze_selected_entry_ids == {"timing"}

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-selection")))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()
            assert list(analyzers_list.selected) == []
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Select an analyzer to see what it reports." in detail_text
            assert "Analyzer:" not in detail_text

    asyncio.run(_run())


def test_textual_analyze_clear_output_clears_session_log_only() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                ),
            ],
            analysis_handlers={"run_checks_result": lambda _cfg: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("comment-code")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            app_instance._write_output("extra output")
            await pilot.pause()

            assert "comment-code" in app_instance._analyze_selected_entry_ids
            assert "Analyzer: Commented-out code" in str(
                app_instance.query_one("#analyze-detail", _CompatStatic).renderable
            )
            assert "Analyzer: Commented-out code" not in getattr(app_instance.query_one("#output"), "text", "")

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-output")))
            await pilot.pause()

            assert getattr(app_instance.query_one("#output"), "text", "") == ""
            assert "comment-code" in app_instance._analyze_selected_entry_ids
            assert "Analyzer: Commented-out code" in str(
                app_instance.query_one("#analyze-detail", _CompatStatic).renderable
            )
            assert str(app_instance.query_one("#output-title").renderable) == "Run log"

    asyncio.run(_run())


def test_textual_analyze_clear_selection_leaves_output_intact() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(
                    key="comment-code",
                    name="Commented-out code",
                    description="Detect commented-out code.",
                    category="code-quality",
                ),
            ],
            analysis_handlers={"run_checks_result": lambda _cfg: None},
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            analyzers_list = app_instance.query_one("#analyze-section-analyzers")
            analyzers_list.select("comment-code")
            app_instance._sync_analyze_selection_from_selection_list(analyzers_list)
            app_instance._refresh_analyzer_detail()
            app_instance._refresh_shell_state()
            app_instance._write_output("extra output")
            await pilot.pause()

            assert "comment-code" in app_instance._analyze_selected_entry_ids
            assert getattr(app_instance.query_one("#output"), "text", "") != ""

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-selection")))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()
            output_text = getattr(app_instance.query_one("#output"), "text", "")
            status_text = str(app_instance.query_one("#status-message").renderable)
            assert "extra output" in output_text
            assert "Cleared the analyzer selection." in status_text
            assert "Cleared the analyzer selection." not in output_text
            assert load_project(app_instance._project.path).data["analyzers"] == []

    asyncio.run(_run())


def test_textual_analyze_view_does_not_compose_secondary_actions_row() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})

        async with app_instance.run_test(size=(80, 24)) as pilot:
            await pilot.pause()

            assert app_instance.query_one("#analyze-actions-primary") is not None
            assert len(list(app_instance.query("#analyze-actions-secondary"))) == 0

    asyncio.run(_run())


def test_textual_unchanged_analyzer_options_keep_the_list_scroll() -> None:
    app_instance = make_textual_app()
    items = (app_textual_analyze_module._AnalyzerItem("a", "A", "", "correctness"),)

    class ListStub:
        highlighted = 0

        def __init__(self) -> None:
            self.clear_count = 0
            self.selected: set[str] = set()

        def clear_options(self) -> None:
            self.clear_count += 1

        def add_options(self, _options: object) -> None:
            return None

    stub = ListStub()

    app_instance._update_analyze_selection_list(stub, items)
    app_instance._update_analyze_selection_list(stub, items)

    assert stub.clear_count == 1


def test_textual_analyzer_options_marker_records_the_built_options() -> None:
    app_instance = make_textual_app()
    items = (app_textual_analyze_module._AnalyzerItem("timing", "Timing", "", "correctness"),)
    selection_list = SelectionList(("Timing", "timing", False), id="analyze-section-analyzers")
    cache = app_textual_analyze_module._ANALYZE_OPTIONS_CACHE

    assert selection_list not in cache
    app_instance._update_analyze_selection_list(selection_list, items)

    assert cache[selection_list] == [("Timing", "timing", False)]


def test_textual_analyzer_options_marker_is_replaced_when_a_selection_changes() -> None:
    app_instance = make_textual_app()
    items = (app_textual_analyze_module._AnalyzerItem("timing", "Timing", "", "correctness"),)
    selection_list = SelectionList(("Timing", "timing", False), id="analyze-section-analyzers")
    cache = app_textual_analyze_module._ANALYZE_OPTIONS_CACHE

    app_instance._update_analyze_selection_list(selection_list, items)
    app_instance._analyze_selected_entry_ids = {"timing"}
    app_instance._update_analyze_selection_list(selection_list, items)

    assert cache[selection_list] == [("Timing", "timing", True)]
    assert set(selection_list.selected) == {"timing"}


def test_textual_analyzer_options_marker_disappears_with_the_widget() -> None:
    app_instance = make_textual_app()
    items = (app_textual_analyze_module._AnalyzerItem("timing", "Timing", "", "correctness"),)
    cache = app_textual_analyze_module._ANALYZE_OPTIONS_CACHE
    selection_list = SelectionList(("Timing", "timing", False), id="analyze-section-analyzers")
    baseline = len(cache)

    app_instance._update_analyze_selection_list(selection_list, items)
    reference = weakref.ref(selection_list)
    after_insert = len(cache)

    assert after_insert == baseline + 1
    del selection_list
    gc.collect()

    assert reference() is None
    assert len(cache) < after_insert


def test_textual_run_without_a_selection_shows_the_selection_guidance() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA"]},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented out code", description="", category="style"),
                SimpleNamespace(key="timing", name="Timing", description="", category="correctness"),
            ],
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._analyze_selected_entry_ids.clear()
            app_instance._run_selected_analyzers()
            await pilot.pause()

            output_text = getattr(app_instance.query_one("#output"), "text", "")
            status_text = str(app_instance.query_one("#status-message").renderable)
            assert "Select at least one analyzer to run." in status_text
            assert "No analyzers selected" in output_text
            assert "comment-code" in output_text
            assert "timing" in output_text

    asyncio.run(_run())


def test_textual_project_load_preselects_the_project_analyzers(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": []},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented out code", description="", category="style"),
                SimpleNamespace(key="timing", name="Timing", description="", category="correctness"),
            ],
        )
        project_dir = tmp_path / "seeded"
        project = init_project(project_dir / ".slproj")
        data = project.data
        data["analyzers"] = ["timing", "not-a-real-analyzer"]
        save_project(project.path, data)

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._load_project_object(load_project(project.path))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"timing"}

    asyncio.run(_run())


def test_textual_project_load_with_an_empty_analyzer_list_selects_none(tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": []},
            get_enabled_analyzers_fn=lambda: [
                SimpleNamespace(key="comment-code", name="Commented out code", description="", category="style"),
                SimpleNamespace(key="timing", name="Timing", description="", category="correctness"),
            ],
        )
        project_dir = tmp_path / "empty-selection"
        project = init_project(project_dir / ".slproj")
        assert project.data["analyzers"] == []

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._load_project_object(load_project(project.path))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == set()

    asyncio.run(_run())


def test_textual_project_load_and_list_refresh_do_not_write_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[Path] = []
    monkeypatch.setattr(
        app_textual_actions_module,
        "_save_slproj",
        lambda path, _data: writes.append(path),
    )
    app_instance = make_textual_app(get_enabled_analyzers_fn=lambda: [_analyzer_spec("timing", name="Timing")])

    async def _run() -> None:
        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._apply_loaded_project(app_instance._project)
            await pilot.pause()
            app_instance._refresh_analyze_list()
            await pilot.pause()

            assert writes == []

    asyncio.run(_run())


def test_textual_project_scan_keeps_a_duplicate_unit_as_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan = TargetScan(warnings=["Target 'X' is provided by both root A and root B."])
    monkeypatch.setattr(app_textual_actions_module, "scan_project_targets", lambda _cfg: scan)
    app_instance = make_textual_app()

    async def _run() -> None:
        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._refresh_project_scan()
            await pilot.pause()

            assert app_instance._project_scan_warnings
            assert app_instance._project_scan_errors == ()
            assert "Configuration setup error" not in app_instance._analyze_note_text()

    asyncio.run(_run())


def test_textual_analyzer_selection_toggle_auto_saves_the_project() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing"),
                _analyzer_spec("state-inference", name="State inference"),
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            selection_list.select("state-inference")
            app_instance.on_selection_list_selection_toggled(SelectionList.SelectionToggled(selection_list, 0))
            await pilot.pause()

            assert load_project(app_instance._project.path).data["analyzers"] == ["state-inference"]

    asyncio.run(_run())


def test_textual_select_all_analyzers_auto_saves_every_key() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing"),
                _analyzer_spec("state-inference", name="State inference"),
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-select-all")))
            await pilot.pause()

            assert load_project(app_instance._project.path).data["analyzers"] == ["state-inference", "timing"]

    asyncio.run(_run())


def test_textual_clear_selection_auto_saves_an_empty_list_and_reload_selects_none() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing"),
                _analyzer_spec("state-inference", name="State inference"),
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-select-all")))
            await pilot.pause()
            assert load_project(app_instance._project.path).data["analyzers"] == ["state-inference", "timing"]

            app_instance.on_button_pressed(Button.Pressed(Button("", id="analyze-clear-selection")))
            await pilot.pause()

            assert load_project(app_instance._project.path).data["analyzers"] == []
            app_instance._load_project_object(load_project(app_instance._project.path))
            await pilot.pause()
            assert app_instance._analyze_selected_entry_ids == set()

    asyncio.run(_run())


def test_textual_analyzer_help_is_not_written_to_session_output() -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._write_output("run log line")
            await pilot.pause()
            lines_before = list(app_instance._session_output_lines)
            app_instance._analyze_focused_entry_id = "timing"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()

            assert app_instance._session_output_lines == lines_before
            assert "Analyzer: Timing" in str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)

    asyncio.run(_run())


def _analyzer_spec(
    key: str, *, name: str = "", description: str = "", category: str = "", slow: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(key=key, name=name, description=description, category=category, slow=slow)


def _two_analyzer_app() -> Any:
    """The factory returns the dynamic test surface; see make_textual_app."""
    return make_textual_app(
        get_enabled_analyzers_fn=lambda: [
            _analyzer_spec("timing", name="Timing", description="Scan-cycle timing hazards", category="correctness"),
            _analyzer_spec(
                "state-inference",
                name="State inference",
                description="Detect incorrect state inference.",
                category="correctness",
            ),
        ]
    )


def test_textual_analyzer_selection_toggle_updates_state_and_detail() -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            selection_list.select("state-inference")
            app_instance.on_selection_list_selection_toggled(SelectionList.SelectionToggled(selection_list, 0))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"state-inference"}
            assert app_instance._analyze_focused_entry_id == "state-inference"
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Analyzer: State inference" in detail_text
            assert "Analyzer: State inference" not in getattr(app_instance.query_one("#output"), "text", "")
            assert app_instance.query_one("#analyze-run-selected").disabled is False

            # Suppressed events leave the selection alone.
            app_instance._suppress_analyze_events = True
            try:
                selection_list.select("timing")
                app_instance.on_selection_list_selection_toggled(SelectionList.SelectionToggled(selection_list, 1))
                await pilot.pause()
            finally:
                app_instance._suppress_analyze_events = False

            assert app_instance._analyze_selected_entry_ids == {"state-inference"}

            # A selection list from another view never feeds the analyzer state.
            other_list = SimpleNamespace(id="results-runs", selected=["timing"], highlighted=0)
            app_instance.on_selection_list_selection_toggled(SimpleNamespace(selection_list=other_list))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"state-inference"}

    asyncio.run(_run())


def test_textual_analyzer_selection_toggle_without_a_highlighted_row_keeps_the_focused_help() -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            focused_before = app_instance._analyze_focused_entry_id
            assert focused_before == "state-inference"

            selection_list = _SelectionListStub(
                widget_id="analyze-section-analyzers",
                highlighted=None,
                selected=("timing",),
            )
            app_instance.on_selection_list_selection_toggled(SimpleNamespace(selection_list=selection_list))
            await pilot.pause()

            assert app_instance._analyze_selected_entry_ids == {"timing"}
            assert app_instance._analyze_focused_entry_id == focused_before
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Analyzer: State inference" in detail_text

    asyncio.run(_run())


def test_textual_analyzer_selection_highlight_updates_the_help_panel_once() -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")

            # Suppressed events are ignored.
            app_instance._suppress_analyze_events = True
            try:
                selection_list.focus()
                selection_list.highlighted = 1
                app_instance.on_selection_list_selection_highlighted(
                    SelectionList.SelectionHighlighted(selection_list, 1)
                )
                await pilot.pause()
            finally:
                app_instance._suppress_analyze_events = False

            assert app_instance._analyze_focused_entry_id != "timing"

            # An unfocused list does not move the help panel.
            unfocused_list = SimpleNamespace(id="analyze-section-analyzers", has_focus=False, highlighted=1)
            app_instance.on_selection_list_selection_highlighted(SimpleNamespace(selection_list=unfocused_list))
            await pilot.pause()
            assert app_instance._analyze_focused_entry_id != "timing"

            # A list with no highlight selected does not move the help panel.
            no_highlight_list = SimpleNamespace(id="analyze-section-analyzers", has_focus=True, highlighted=None)
            app_instance.on_selection_list_selection_highlighted(SimpleNamespace(selection_list=no_highlight_list))
            await pilot.pause()
            assert app_instance._analyze_focused_entry_id != "timing"

            # The real highlight path moves focus and writes the help text.
            app_instance.set_focus(None)
            await pilot.pause()
            selection_list.focus()
            await pilot.pause()
            selection_list.highlighted = 1
            app_instance.on_selection_list_selection_highlighted(SelectionList.SelectionHighlighted(selection_list, 1))
            await pilot.pause()

            assert app_instance._analyze_focused_entry_id == "timing"
            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert detail_text.count("Analyzer: Timing") == 1

            # Highlighting the already-focused entry does not duplicate the help text.
            app_instance.on_selection_list_selection_highlighted(SelectionList.SelectionHighlighted(selection_list, 1))
            await pilot.pause()

            assert detail_text_count(app_instance, "Analyzer: Timing") == 1

    asyncio.run(_run())


def detail_text_count(app_instance: app_textual.SattLintTextualApp, needle: str) -> int:
    detail = app_instance.query_one("#analyze-detail", _CompatStatic)
    return str(detail.renderable).count(needle)


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        (
            [
                _analyzer_spec("alpha-key", name="Alpha", description="Alpha description", category="correctness"),
            ],
            (("alpha-key", "Alpha", "Alpha description", "correctness"),),
        ),
        (
            (_analyzer_spec("tuple-key", name="Tuple", description="Tuple description", category="style"),),
            (("tuple-key", "Tuple", "Tuple description", "style"),),
        ),
        ([_analyzer_spec("")], ()),
        ("not-an-analyzer-sequence", ()),
        (None, ()),
    ],
    ids=["list", "tuple", "empty-key", "unsupported", "unavailable"],
)
def test_textual_available_analyzer_items_accepts_registry_shapes(
    specs: object, expected: tuple[tuple[str, str, str, str], ...]
) -> None:
    app_instance = make_textual_app(get_enabled_analyzers_fn=lambda: specs)

    items = app_instance._available_analyzer_items()

    assert tuple((item.entry_id, item.label, item.description, item.category) for item in items) == expected


def test_textual_available_analyzer_items_pretty_prints_a_key_and_defaults_the_category() -> None:
    app_instance = make_textual_app(
        get_enabled_analyzers_fn=lambda: [_analyzer_spec("commented-out-code", description="")]
    )

    items = app_instance._available_analyzer_items()

    assert tuple((item.entry_id, item.label, item.description, item.category) for item in items) == (
        ("commented-out-code", "Commented Out Code", "", "correctness"),
    )
    assert items[0].slow is False


def test_textual_available_analyzer_items_reads_the_slow_marker() -> None:
    app_instance = make_textual_app(
        get_enabled_analyzers_fn=lambda: [
            _analyzer_spec("variables", name="Variable issues", category="correctness", slow=True),
            _analyzer_spec("sfc", name="SFC checks", category="correctness"),
        ]
    )

    items = {item.entry_id: item for item in app_instance._available_analyzer_items()}

    assert items["variables"].slow is True
    assert items["sfc"].slow is False


def test_textual_analyzer_entry_lookup_reports_unknown_and_missing_entries() -> None:
    app_instance = make_textual_app(
        get_enabled_analyzers_fn=lambda: [_analyzer_spec("timing", name="Timing", category="correctness")]
    )

    assert app_instance._analyzer_entry(None) is None
    assert app_instance._analyzer_entry("not-an-analyzer") is None
    assert app_instance._analyzer_entry("timing").label == "Timing"


class _SelectionListStub:
    """A minimal selection-list surface for the defensive branch tests."""

    def __init__(
        self,
        *,
        widget_id: str | None,
        highlighted: int | None = None,
        option_value: str = "",
        option_error: bool = False,
        selected: tuple[str, ...] = (),
    ) -> None:
        self.id = widget_id
        self.highlighted = highlighted
        self.selected = selected
        self._option_value = option_value
        self._option_error = option_error

    def get_option_at_index(self, _index: int) -> SimpleNamespace:
        if self._option_error:
            raise OptionDoesNotExist("missing option")
        return SimpleNamespace(value=self._option_value)


@pytest.mark.parametrize(
    ("stub", "expected"),
    [
        (_SelectionListStub(widget_id="results-runs", highlighted=0, option_value="timing"), None),
        (_SelectionListStub(widget_id="analyze-section-analyzers", highlighted=None), None),
        (_SelectionListStub(widget_id="analyze-section-analyzers", highlighted=-1), None),
        (
            _SelectionListStub(widget_id="analyze-section-analyzers", highlighted=0, option_error=True),
            None,
        ),
        (_SelectionListStub(widget_id="analyze-section-analyzers", highlighted=0, option_value=" timing "), "timing"),
        (_SelectionListStub(widget_id="analyze-section-analyzers", highlighted=0, option_value=""), None),
    ],
    ids=["foreign-list", "no-highlight", "negative-highlight", "missing-option", "value", "blank-value"],
)
def test_textual_highlighted_entry_lookup_handles_absent_widget_state(
    stub: _SelectionListStub, expected: str | None
) -> None:
    app_instance = make_textual_app()

    assert app_instance._selection_list_highlighted_entry_id(stub) == expected


def test_textual_section_id_from_list_only_matches_analyzer_lists() -> None:
    app_instance = make_textual_app()

    assert app_instance._analyze_section_id_from_list(SimpleNamespace(id="results-runs")) is None
    assert app_instance._analyze_section_id_from_list(SimpleNamespace(id=None)) is None
    assert app_instance._analyze_section_id_from_list(SimpleNamespace(id="analyze-section-analyzers")) == "analyzers"


def test_textual_sync_selection_ignores_foreign_selection_lists() -> None:
    app_instance = make_textual_app(
        get_enabled_analyzers_fn=lambda: [_analyzer_spec("timing", name="Timing", category="correctness")]
    )
    app_instance._analyze_selected_entry_ids = {"timing"}

    synced = app_instance._sync_analyze_selection_from_selection_list(
        _SelectionListStub(widget_id="results-runs", selected=("state-inference",))
    )

    assert synced is False
    assert app_instance._analyze_selected_entry_ids == {"timing"}


def test_textual_analyzer_entry_description_explains_a_missing_selection() -> None:
    app_instance = make_textual_app()

    assert app_instance._analyzer_entry_description(None) == ("Select an analyzer to see what it reports.")


def test_textual_list_rebuild_highlights_the_focused_entry_without_scrolling_away() -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            first = app_textual_analyze_module._AnalyzerItem("timing", "Timing (updated)", "", "correctness")
            second = app_textual_analyze_module._AnalyzerItem(
                "state-inference", "State inference (updated)", "", "correctness"
            )

            app_instance._analyze_focused_entry_id = None
            app_instance._update_analyze_selection_list(selection_list, (first, second))
            assert selection_list.highlighted == 0

            app_instance._analyze_focused_entry_id = "state-inference"
            app_instance._update_analyze_selection_list(
                selection_list,
                (
                    app_textual_analyze_module._AnalyzerItem("timing", "Timing (rebuilt)", "", "correctness"),
                    app_textual_analyze_module._AnalyzerItem(
                        "state-inference", "State inference (rebuilt)", "", "correctness"
                    ),
                ),
            )
            assert selection_list.highlighted == 1

            app_instance._analyze_focused_entry_id = "not-an-analyzer"
            app_instance._update_analyze_selection_list(
                selection_list,
                (
                    app_textual_analyze_module._AnalyzerItem("timing", "Timing (final)", "", "correctness"),
                    app_textual_analyze_module._AnalyzerItem(
                        "state-inference", "State inference (final)", "", "correctness"
                    ),
                ),
            )
            assert selection_list.highlighted == 0

    asyncio.run(_run())


def test_textual_list_update_with_no_items_clears_options_without_highlighting() -> None:
    app_instance = make_textual_app()
    selection_list = SelectionList(("A", "a", False), id="analyze-section-analyzers")

    app_instance._update_analyze_selection_list(selection_list, ())

    assert selection_list.option_count == 0


def test_textual_analyze_list_without_a_project_shows_the_open_configuration_notice() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._refresh_analyze_list()
            await pilot.pause()
            app_instance._refresh_analyze_list()
            await pilot.pause()

            host = app_instance.query_one("#analyze-list-host")
            assert len(host.children) == 1
            assert "No configuration is open." in str(host.children[0].renderable)

    asyncio.run(_run())


def test_textual_analyze_list_restores_the_section_title_when_it_was_removed() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing", description="Scan-cycle timing hazards")
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance.query_one("#analyze-section-title").remove()
            await pilot.pause()

            app_instance._refresh_analyze_list()
            await pilot.pause()

            assert str(app_instance.query_one("#analyze-section-title").renderable) == "Analyzers"
            assert app_instance.query_one("#analyze-section-analyzers").option_count == 1

    asyncio.run(_run())


def test_textual_analyze_list_rebuilds_after_its_widgets_are_removed() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing", description="Scan-cycle timing hazards")
            ]
        )
        app_instance._analyze_focused_entry_id = "timing"

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            await app_instance.query_one("#analyze-section-title").remove()
            await app_instance.query_one("#analyze-section-analyzers").remove()
            await pilot.pause()

            container = app_instance.query_one("#analyze-list-host")
            await container.mount(_CompatStatic("stale", id="stale-marker"))
            await pilot.pause()

            app_instance._refresh_analyze_list()
            await pilot.pause()

            assert list(app_instance.query("#stale-marker")) == []

            assert str(app_instance.query_one("#analyze-section-title").renderable) == "Analyzers"
            note_texts = [str(widget.renderable) for widget in app_instance.query(".analyze-section-note")]
            assert note_texts == ["Select analyzers to run. Changes save automatically."]
            selection_list = app_instance.query_one("#analyze-section-analyzers")
            assert selection_list.option_count == 1
            assert selection_list.highlighted == 0

    asyncio.run(_run())


def test_textual_analyze_list_skips_the_note_for_a_section_without_a_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(get_enabled_analyzers_fn=lambda: [])
        section = app_textual_analyze_module._AnalyzerSectionSpec("analyzers", "Analyzers", "")
        monkeypatch.setattr(app_instance, "_analyzer_section_groups", lambda: ((section, ()),))

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            await app_instance.query_one("#analyze-list-host").remove_children()
            await pilot.pause()

            app_instance._refresh_analyze_list()
            await pilot.pause()

            assert str(app_instance.query_one("#analyze-section-title").renderable) == "Analyzers"
            assert list(app_instance.query(".analyze-section-note")) == []
            assert app_instance.query_one("#analyze-section-analyzers").option_count == 0

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("focused_entry_id", "expected_highlight"),
    [(None, 0), ("not-an-analyzer", 0), ("timing", 1)],
    ids=["no-focused-entry", "unknown-focused-entry", "focused-entry"],
)
def test_textual_analyze_list_rebuild_highlights_the_expected_entry(
    monkeypatch: pytest.MonkeyPatch, focused_entry_id: str | None, expected_highlight: int
) -> None:
    async def _run() -> None:
        app_instance = _two_analyzer_app()
        monkeypatch.setattr(app_instance, "_normalize_analyze_state", lambda: None)
        app_instance._analyze_focused_entry_id = focused_entry_id

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            await app_instance.query_one("#analyze-list-host").remove_children()
            await pilot.pause()

            app_instance._refresh_analyze_list()
            await pilot.pause()

            selection_list = app_instance.query_one("#analyze-section-analyzers")
            assert selection_list.option_count == 2
            assert selection_list.highlighted == expected_highlight

    asyncio.run(_run())


def test_textual_focused_analyzer_help_handles_multiline_fields_in_the_detail_area() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec(
                    "timing",
                    name="Timing",
                    description="First line\nSecond line",
                    category="Group\nSub",
                )
            ]
        )

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            app_instance._analyze_focused_entry_id = "timing"
            lines_before = list(app_instance._session_output_lines)
            app_instance._refresh_analyzer_detail()
            await pilot.pause()

            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Category: Group\nSub" in detail_text
            assert "Description: First line\nSecond line" in detail_text
            assert app_instance._session_output_lines == lines_before

    asyncio.run(_run())


class _DetailRecorder:
    """A detail widget that only records the content it is asked to show."""

    def __init__(self) -> None:
        self.updates: list[object] = []

    def update(self, content: object) -> None:
        self.updates.append(content)


def test_textual_focused_analyzer_help_writes_multiline_fields_to_the_detail_area(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    item = app_textual_analyze_module._AnalyzerItem("timing", "Timing", "", "Group\nSub")
    detail = _DetailRecorder()

    monkeypatch.setattr(app_instance, "_analyzer_entry", lambda _entry_id: item)
    monkeypatch.setattr(app_instance, "_analyzer_entry_description", lambda _item: "First line\nSecond line")
    monkeypatch.setattr(app_instance, "query_exactly_one", lambda *_args, **_kwargs: detail)
    app_instance._session_output_lines.clear()
    app_instance._analyze_help_entry_id = None

    app_instance._refresh_analyzer_detail()

    assert app_instance._session_output_lines == []
    assert [str(content) for content in detail.updates] == [
        "Analyzer: Timing\nKey: timing\nCategory: Group\nSub\nScope: per-target\nSource: Built-in analyzer\n\nDescription: First line\nSecond line"
    ]


def test_textual_analyzer_detail_scrolls_when_content_overflows() -> None:
    description = "\n".join(f"Line {index}" for index in range(40))

    async def _run() -> None:
        app_instance = make_textual_app(
            get_enabled_analyzers_fn=lambda: [
                _analyzer_spec("timing", name="Timing", description=description),
            ]
        )

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()

            app_instance._analyze_focused_entry_id = "timing"
            app_instance._refresh_analyzer_detail()
            await pilot.pause()

            scroll = app_instance.query_one("#analyze-detail-scroll", VerticalScroll)
            assert scroll.max_scroll_y > 0

    asyncio.run(_run())


def test_textual_focused_analyzer_help_omits_empty_category_and_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    item = app_textual_analyze_module._AnalyzerItem("timing", "Timing", "", "")
    detail = _DetailRecorder()

    monkeypatch.setattr(app_instance, "_analyzer_entry", lambda _entry_id: item)
    monkeypatch.setattr(app_instance, "_analyzer_entry_description", lambda _item: "")
    monkeypatch.setattr(app_instance, "query_exactly_one", lambda *_args, **_kwargs: detail)
    app_instance._session_output_lines.clear()
    app_instance._analyze_help_entry_id = None

    app_instance._refresh_analyzer_detail()

    assert app_instance._session_output_lines == []
    assert [str(content) for content in detail.updates] == [
        "Analyzer: Timing\nKey: timing\nScope: per-target\nSource: Built-in analyzer"
    ]


def test_textual_focused_analyzer_help_reports_when_no_analyzer_is_available() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(get_enabled_analyzers_fn=lambda: [])
        app_instance._analyze_selected_entry_ids.clear()
        app_instance._analyze_help_entry_id = None

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            lines_before = list(app_instance._session_output_lines)
            app_instance._refresh_analyzer_detail()
            await pilot.pause()

            detail_text = str(app_instance.query_one("#analyze-detail", _CompatStatic).renderable)
            assert "Select an analyzer to see what it reports." in detail_text
            assert app_instance._session_output_lines == lines_before

    asyncio.run(_run())


def test_textual_run_selected_analyzers_stops_without_configured_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []})
    messages: list[str] = []
    starts: list[str] = []

    monkeypatch.setattr(app_instance, "_write_output", messages.append)
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))
    monkeypatch.setattr(
        app_instance,
        "_start_action",
        lambda label, _action_fn, *, action_id, marks_dirty=False, clear_dirty_on_success=False, cancellable=False: (
            starts.append(label)
        ),
    )

    app_instance._run_selected_analyzers()

    assert starts == []
    assert messages == ["No configured analysis targets are available for analysis."]
