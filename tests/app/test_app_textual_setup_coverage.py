# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Focused branches for Setup target building, inline edits, and status text.

The end-to-end Setup flows already drive the happy path. These tests pin the
seams those flows only reach when a widget is absent, a dialog is disabled, a
directory list already matches, or a target is rejected.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from rich.text import Text
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import ListView

from sattlint import ui as app_textual
from sattlint.runs import RunSummary
from sattlint.ui import _app_textual_setup_actions as setup_actions_module
from sattlint.ui import _app_textual_setup_display as setup_display_module
from sattlint.ui import _app_textual_setup_targets as setup_targets_module
from sattlint.ui import _app_textual_shared as setup_shared_module
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    typed_cfg,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def _raise_missing_widget(selector: str, expect_type: object = None) -> object:
    """Stand in for ``query_one`` when the shell has no mounted widget to find."""
    del selector, expect_type
    raise NoMatches("widget is not mounted")


class _FakeListView:
    """Minimal list view with only the row count and highlight the helper reads."""

    def __init__(self, *, count: int) -> None:
        self.children = [object()] * count
        self.index: int | None = None


def _target_app(
    tmp_path: Path,
    *,
    targets: list[str],
    mode: str = "draft",
    program_dir: Path | None = None,
) -> app_textual.SattLintTextualApp:
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": list(targets),
        "program_dir": str(program_dir) if program_dir is not None else "",
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": mode,
    }
    return make_textual_app(cfg=cfg, project=False)


def _program_dir_with_target(tmp_path: Path) -> Path:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "TargetA.s").write_text("draft", encoding="utf-8")
    return program_dir


# ---------------------------------------------------------------------------
# Setup display text
# ---------------------------------------------------------------------------


def test_setup_value_text_omits_an_absent_detail() -> None:
    value = setup_display_module._setup_value_text("value")

    assert isinstance(value, Text)
    assert value.plain == "value"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("Custom_Mode", "Custom Mode\nCustom mode"),
        ("draft", "Draft mode\n.s and .l files"),
        ("official", "Official mode\n.x and .z files"),
        ("", "Official mode\n.x and .z files"),
    ],
)
def test_setup_mode_text_labels_each_mode(mode: str, expected: str) -> None:
    value = setup_display_module._setup_mode_text(mode)

    assert isinstance(value, Text)
    assert value.plain == expected


def test_summary_text_prefers_configured_targets() -> None:
    empty = make_textual_app(cfg={"analyzed_programs_and_libraries": []}, project=False)
    configured = make_textual_app(
        cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        project=False,
    )

    assert empty._summary_text() == "targets"
    assert configured._summary_text() == "TargetA\nTargetB"


def test_active_job_elapsed_text_includes_hours() -> None:
    app_instance = make_textual_app(project=False)
    app_instance._active_job_started_at = time.monotonic() - 3662.5

    elapsed = app_instance._active_job_elapsed_text()

    assert elapsed is not None
    assert re.fullmatch(r"1:01:0[23]", elapsed)


@pytest.mark.parametrize(
    "table",
    [
        {"retention_lines": 0},
        {"retention_lines": True},
        {"retention_lines": "many"},
        {"retention_lines": -3},
    ],
)
def test_retention_lines_from_table_rejects_invalid_values(table: dict[str, object]) -> None:
    assert setup_display_module._retention_lines_from_table(table) == 4000


# ---------------------------------------------------------------------------
# Session output title spinner
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("busy", "action_id"),
    [(False, "action-analyze"), (True, "action-run"), (True, None)],
)
def test_advance_output_title_spinner_ignores_inactive_jobs(busy: bool, action_id: str | None) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._busy = busy
    app_instance._active_job_action_id = action_id

    app_instance._advance_output_title_spinner()

    assert getattr(app_instance, "_output_title_spinner_frame_index", 0) == 0


def test_advance_output_title_spinner_tolerates_a_missing_title(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._busy = True
    app_instance._active_job_action_id = "action-analyze"
    refreshed: list[bool] = []
    monkeypatch.setattr(app_instance, "_refresh_status_progress", lambda: refreshed.append(True))
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)

    app_instance._advance_output_title_spinner()

    assert app_instance._output_title_spinner_frame_index == 1
    assert refreshed == [True]


# ---------------------------------------------------------------------------
# Inline edit prompts and the extra-library removal menu
# ---------------------------------------------------------------------------


def test_prompt_setup_value_ignores_an_active_request(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._active_request = setup_shared_module.InteractionRequest(kind="prompt")
    presented: list[object] = []
    monkeypatch.setattr(app_instance, "present_request", lambda *args, **kwargs: presented.append(args))

    app_instance._prompt_setup_value("program_dir", label="program_dir")

    assert presented == []


def test_prompt_setup_value_ignores_an_unchanged_list(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {"analyzed_programs_and_libraries": [], "other_lib_dirs": ["/libs/one"]}
    app_instance = make_textual_app(cfg=cfg, project=False)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )

    app_instance._prompt_setup_value("other_lib_dirs", label="other_lib_dirs", is_list=True)
    callback = captured["callback"]
    assert callable(callback)
    callback("/libs/one")

    assert cfg["other_lib_dirs"] == ["/libs/one"]


def test_prompt_setup_value_rejects_missing_list_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {"analyzed_programs_and_libraries": [], "other_lib_dirs": ["/libs/one"]}
    app_instance = make_textual_app(cfg=cfg, project=False)
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_setup_value("other_lib_dirs", label="other_lib_dirs", is_list=True)
    callback = captured["callback"]
    assert callable(callback)
    callback("/missing-one\n/missing-two")

    assert errors == [("Invalid folder", "These folders do not exist: /missing-one, /missing-two")]
    assert cfg["other_lib_dirs"] == ["/libs/one"]


def test_prompt_setup_value_ignores_an_unchanged_single_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {"analyzed_programs_and_libraries": [], "program_dir": "/existing"}
    app_instance = make_textual_app(cfg=cfg, project=False)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )

    app_instance._prompt_setup_value("program_dir", label="program_dir")
    callback = captured["callback"]
    assert callable(callback)
    callback("/existing")

    assert cfg["program_dir"] == "/existing"


def test_remove_other_lib_dir_ignores_an_active_request(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "other_lib_dirs": ["/libs/one"],
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    app_instance._active_request = setup_shared_module.InteractionRequest(kind="prompt")
    presented: list[object] = []
    monkeypatch.setattr(app_instance, "present_request", lambda *args, **kwargs: presented.append(args))

    app_instance._remove_other_lib_dir()

    assert presented == []
    assert cfg["other_lib_dirs"] == ["/libs/one"]


# ---------------------------------------------------------------------------
# Target list building
# ---------------------------------------------------------------------------


def test_replace_setup_list_value_skips_unchanged_values(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {"analyzed_programs_and_libraries": ["TargetA"]}
    app_instance = make_textual_app(cfg=cfg, project=False)
    marked: list[object] = []
    monkeypatch.setattr(app_instance, "_mark_setup_changed", lambda *args, **kwargs: marked.append(args))

    app_instance._replace_setup_list_value(
        "analyzed_programs_and_libraries",
        ["TargetA"],
        message="unchanged",
    )

    assert marked == []
    assert cfg["analyzed_programs_and_libraries"] == ["TargetA"]


def test_refresh_setup_target_list_returns_when_the_list_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)
    app_instance._selected_configured_target = "TargetA"

    app_instance._refresh_setup_target_list()

    assert app_instance._selected_configured_target == "TargetA"


def test_refresh_setup_target_list_clears_a_stale_selection() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            app_instance._selected_configured_target = "Gone"
            app_instance._refresh_setup_target_list()
            await pilot.pause()

            assert app_instance._selected_configured_target is None
            assert app_instance.query_one("#setup-target-remove").disabled is True

    asyncio.run(_run())


def test_setup_candidate_lookup_tolerates_a_missing_name(tmp_path: Path) -> None:
    program_dir = _program_dir_with_target(tmp_path)
    app_instance = _target_app(tmp_path, targets=[], program_dir=program_dir)

    app_instance._set_setup_candidate_by_name("Missing")

    assert app_instance._setup_candidate_index == 0


def test_apply_setup_target_index_checks_row_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)
    app_instance._setup_target_names_list = ["TargetA"]

    out_of_range = _FakeListView(count=1)
    setup_targets_module._apply_setup_target_index(
        app_instance,
        cast(ListView, out_of_range),
        1,
    )
    assert out_of_range.index is None

    unknown_name = _FakeListView(count=1)
    app_instance._setup_target_names_list = []
    setup_targets_module._apply_setup_target_index(
        app_instance,
        cast(ListView, unknown_name),
        0,
    )
    assert unknown_name.index == 0


def test_selected_setup_target_index_uses_identity_keys() -> None:
    app_instance = make_textual_app(project=False)
    app_instance._setup_target_names_list = ["TargetA", "TargetB"]

    app_instance._selected_configured_target = None
    assert setup_targets_module._selected_setup_target_index(app_instance) is None

    app_instance._selected_configured_target = "TargetB"
    assert setup_targets_module._selected_setup_target_index(app_instance) == 1

    app_instance._selected_configured_target = "targeta"
    assert setup_targets_module._selected_setup_target_index(app_instance) == 0

    app_instance._selected_configured_target = "Gone"
    assert setup_targets_module._selected_setup_target_index(app_instance) is None


def _highlight(app_instance: app_textual.SattLintTextualApp, *, index: int | None, child_count: int) -> SimpleNamespace:
    list_view = SimpleNamespace(
        id="setup-target-listview",
        index=index,
        children=[object()] * child_count,
    )
    app_instance.on_list_view_highlighted(cast(ListView.Highlighted, SimpleNamespace(list_view=list_view)))
    return list_view


def test_list_highlight_restores_the_selected_row_after_a_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)
    app_instance._setup_target_names_list = ["TargetA"]
    app_instance._selected_configured_target = "TargetA"

    list_view = _highlight(app_instance, index=None, child_count=1)

    assert list_view.index == 0
    assert app_instance._selected_configured_target == "TargetA"


def test_list_highlight_clears_the_selection_for_an_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)
    app_instance._setup_target_names_list = ["TargetA"]
    app_instance._selected_configured_target = "TargetA"

    _highlight(app_instance, index=None, child_count=0)

    assert app_instance._selected_configured_target is None


def test_list_highlight_leaves_the_selection_when_no_row_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    monkeypatch.setattr(app_instance, "query_one", _raise_missing_widget)
    app_instance._setup_target_names_list = ["TargetA"]
    app_instance._selected_configured_target = "Gone"

    _highlight(app_instance, index=None, child_count=1)

    assert app_instance._selected_configured_target == "Gone"


# ---------------------------------------------------------------------------
# Add and remove flows
# ---------------------------------------------------------------------------


def test_add_selected_target_without_candidates_reports_the_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = _target_app(Path.cwd(), targets=[])
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._add_selected_setup_target()

    assert messages == ["No discovered target is available to add from the Setup view."]


def test_add_selected_target_reports_a_name_outside_the_discovered_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_dir = _program_dir_with_target(tmp_path)
    app_instance = _target_app(tmp_path, targets=[], program_dir=program_dir)
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._add_selected_setup_target("Other")

    assert messages == ["Target 'Other' is not currently discovered in the Setup view."]


def test_add_selected_target_reports_an_already_configured_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_dir = _program_dir_with_target(tmp_path)
    app_instance = _target_app(tmp_path, targets=["TargetA"], program_dir=program_dir)
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._add_selected_setup_target("TargetA")

    assert messages == ["Target 'TargetA' is already configured."]


def test_add_selected_target_reports_a_target_unavailable_in_the_current_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_dir = _program_dir_with_target(tmp_path)
    app_instance = _target_app(tmp_path, targets=[], mode="official", program_dir=program_dir)
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._add_selected_setup_target("TargetA")

    assert messages == ["Target 'TargetA' is not available for the current mode 'official'."]


def test_remove_selected_target_without_a_selection_reports_the_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = _target_app(Path.cwd(), targets=[])
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._remove_selected_setup_target()

    assert messages == ["No discovered target is selected in the Setup view."]


def test_add_target_from_path_registers_a_new_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    new_dir = tmp_path / "new-library"
    new_dir.mkdir()
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": "",
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    marked: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        app_instance,
        "_mark_setup_changed",
        lambda message, **kwargs: marked.append((message, kwargs)),
    )

    app_instance._add_target_from_path(new_dir)

    assert cfg["other_lib_dirs"] == [str(new_dir)]
    assert marked == [("Updated directory configuration from file browser.", {"reset_candidate_selection": True})]


# ---------------------------------------------------------------------------
# File browser and directory picker
# ---------------------------------------------------------------------------


def test_open_raw_file_browser_collects_existing_start_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    existing = tmp_path / "libs"
    existing.mkdir()
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": str(tmp_path / "missing-program"),
        "ABB_lib_dir": "",
        "other_lib_dirs": ["   ", str(existing), str(existing), str(tmp_path / "missing-lib")],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    added: list[Path] = []
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda screen, callback=None: pushed.append((screen, callback)),
    )
    monkeypatch.setattr(app_instance, "_add_target_from_path", lambda path: added.append(path))

    app_instance._open_raw_file_browser()

    assert len(pushed) == 1
    screen, callback = pushed[0]
    assert getattr(screen, "_start_paths", None) == [existing]
    assert getattr(screen, "_show_stem", None) is True
    assert callable(callback)

    callback("not-a-path")
    assert added == []
    callback(existing)
    assert added == [existing]


def test_open_raw_file_browser_uses_home_without_configured_folders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": "",
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda screen, callback=None: pushed.append((screen, callback)),
    )

    app_instance._open_raw_file_browser()

    screen, _callback = pushed[0]
    assert getattr(screen, "_start_paths", None) == [Path.home()]


def test_open_dir_picker_seeds_the_browser_from_existing_list_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    second.mkdir()
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": "",
        "ABB_lib_dir": "",
        "other_lib_dirs": [str(first), str(tmp_path / "missing"), str(second)],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda screen, callback=None: pushed.append((screen, callback)),
    )

    app_instance._open_dir_picker("other_lib_dirs", label="other_lib_dirs", is_list=True)

    screen, _callback = pushed[0]
    assert getattr(screen, "_start_paths", None) == [first, second]
    assert getattr(screen, "_directory_only", None) is True


def test_open_dir_picker_seeds_the_browser_from_an_existing_program_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda screen, callback=None: pushed.append((screen, callback)),
    )

    app_instance._open_dir_picker("program_dir", label="program_dir")

    screen, _callback = pushed[0]
    assert getattr(screen, "_start_paths", None) == [program_dir]


def test_open_dir_picker_uses_home_without_an_existing_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": "",
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(
        app_instance,
        "push_screen",
        lambda screen, callback=None: pushed.append((screen, callback)),
    )

    app_instance._open_dir_picker("program_dir", label="program_dir")

    screen, _callback = pushed[0]
    assert getattr(screen, "_start_paths", None) == [Path.home()]


def test_apply_setup_dir_choice_skips_an_unchanged_single_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    persisted: list[bool] = []
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_persist_project", lambda: persisted.append(True) or False)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._apply_setup_dir_choice(
        "program_dir",
        program_dir,
        label="program_dir",
        is_list=False,
    )

    assert persisted == []
    assert messages == []


# ---------------------------------------------------------------------------
# Help, mode, and action gates
# ---------------------------------------------------------------------------


def test_open_help_popup_reports_missing_help_content(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg({"analyzed_programs_and_libraries": []}),
        summarize_targets_fn=lambda _cfg: "targets",
        get_help_text_fn=None,
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    shown: list[str] = []
    monkeypatch.setattr(app_instance, "_show_help_modal", lambda help_text: shown.append(help_text))

    app_instance._open_help_popup()

    assert len(shown) == 1
    assert shown[0].startswith("No help content available.\n\nKeyboard Shortcuts")


@pytest.mark.parametrize(
    ("initial_mode", "expected_mode"),
    [("official", "draft"), ("draft", "official"), ("custom", "official")],
)
def test_toggle_setup_mode_switches_between_official_and_draft(
    initial_mode: str,
    expected_mode: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "mode": initial_mode,
    }
    app_instance = make_textual_app(cfg=cfg, project=False)
    marked: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        app_instance,
        "_mark_setup_changed",
        lambda message, **kwargs: marked.append((message, kwargs)),
    )

    app_instance._toggle_setup_mode()

    assert cfg["mode"] == expected_mode
    assert marked == [("Updated mode from the Setup view.", {"reset_candidate_selection": True})]


def test_targets_action_allowed_reports_when_no_targets_are_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": []}, project=False)
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    assert app_instance._targets_action_allowed("Run selected analyzers") is False
    assert messages == ["No configured analysis targets are available for Run selected analyzers."]


@pytest.mark.parametrize("index", [None, 0, 5])
def test_results_highlight_ignores_out_of_range_rows(
    index: int | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._results_run_summaries = []
    requested: list[str] = []
    monkeypatch.setattr(
        app_instance,
        "_request_results_run_selection",
        lambda run_id: requested.append(run_id),
    )

    setup_targets_module.on_results_runs_list_highlighted(
        app_instance,
        cast(ListView.Highlighted, SimpleNamespace(list_view=SimpleNamespace(index=index))),
    )

    assert requested == []


def test_results_highlight_ignores_an_unfocused_list(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._results_run_summaries = [
        RunSummary(
            run_id="r1",
            started_at="s",
            finished_at="f",
            project_tag="Root",
            target_count=0,
            analyzer_count=0,
            issue_count=0,
            cancelled=False,
        )
    ]
    requested: list[str] = []
    monkeypatch.setattr(
        app_instance,
        "_request_results_run_selection",
        lambda run_id: requested.append(run_id),
    )

    setup_targets_module.on_results_runs_list_highlighted(
        app_instance,
        cast(
            ListView.Highlighted,
            SimpleNamespace(list_view=SimpleNamespace(index=0, has_focus=False)),
        ),
    )

    assert requested == []


def test_results_highlight_ignores_the_rendered_run(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    app_instance._results_run_summaries = [
        RunSummary(
            run_id="r1",
            started_at="s",
            finished_at="f",
            project_tag="Root",
            target_count=0,
            analyzer_count=0,
            issue_count=0,
            cancelled=False,
        )
    ]
    app_instance._results_tree_run_id = "r1"
    requested: list[str] = []
    monkeypatch.setattr(
        app_instance,
        "_request_results_run_selection",
        lambda run_id: requested.append(run_id),
    )

    setup_targets_module.on_results_runs_list_highlighted(
        app_instance,
        cast(
            ListView.Highlighted,
            SimpleNamespace(list_view=SimpleNamespace(index=0, has_focus=True)),
        ),
    )

    assert requested == []


def test_activate_view_refreshes_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(project=False)
    refreshed: list[str] = []
    actions: list[str | None] = []
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: refreshed.append(app_instance._active_view))
    monkeypatch.setattr(app_instance, "_set_active_action", lambda action_id: actions.append(action_id))
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)

    setup_actions_module._activate_view(app_instance, "results")

    assert app_instance._active_view == "results"
    assert refreshed == ["results"]
    assert actions == [None]


def test_setup_value_text_neutralizes_terminal_controls() -> None:
    value = setup_display_module._setup_value_text("Worker\x1b[2J", "/tmp/\x9b31m")

    assert isinstance(value, Text)
    assert "\x1b" not in value.plain
    assert "\x9b" not in value.plain
    assert "?" in value.plain
