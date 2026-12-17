# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Setup view, target selection, and project opening."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Button

from sattlint import config as config_module
from sattlint import ui as app_textual
from sattlint.config.string_capacities import STRING_CAPACITY_KEYS
from sattlint.project.io import init_project, load_project
from sattlint.ui import _app_textual_actions as app_textual_actions_module
from sattlint.ui import _app_textual_settings as app_textual_settings_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
from sattlint.ui import _app_textual_widgets as app_textual_widgets_module
from sattlint.ui._app_textual_shared import _CompatStatic
from tests.helpers.app_textual_support import (
    attach_test_project,
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
    query_any_screen,
    typed_cfg,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_setup_browser_gains_config_mode_class_when_dirty() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+4")
            await pilot.pause()

            setup_browser = app_instance.query_one("#setup-browser")
            assert setup_browser.has_class("config-mode") is False

            app_instance._dirty = True
            app_instance._refresh_view()
            await pilot.pause()
            assert setup_browser.has_class("config-mode") is True

    asyncio.run(_run())


def test_textual_setup_view_shows_selected_target_preview(tmp_path: Path) -> None:
    async def _run() -> None:
        program_dir = tmp_path / "programs"
        abb_dir = tmp_path / "abb"
        program_dir.mkdir()
        abb_dir.mkdir()
        (program_dir / "TargetA.s").write_text("draft")
        (program_dir / "TargetA.l").write_text("deps")
        (abb_dir / "TargetA.x").write_text("official")

        cfg: dict[str, object] = {
            "analyzed_programs_and_libraries": [],
            "program_dir": str(program_dir),
            "ABB_lib_dir": str(abb_dir),
            "other_lib_dirs": [],
            "mode": "draft",
        }
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg(cfg),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )
        attach_test_project(app_instance)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            workspace_host = app_instance.query_one("#workspace-host")
            view_title = app_instance.query_one("#view-title")
            output_pane = app_instance.query_one("#output-pane")
            browse_button = app_instance.query_one("#setup-target-browse")
            remove_button = app_instance.query_one("#setup-target-remove")
            program_button = app_instance.query_one("#setup-edit-program-dir")
            targets_col = app_instance.query_one("#setup-targets-col")
            settings_col = app_instance.query_one("#setup-settings-col")
            assert app_instance._active_view == "setup"
            assert workspace_host.has_class("no-output")
            assert str(getattr(view_title, "renderable", "")) == "Configuration Settings"
            assert output_pane.has_class("is-hidden") is True
            assert app_instance.query_one("#setup-browser").has_class("is-hidden") is False
            assert str(getattr(browse_button, "label", "")) == "Add"
            assert str(getattr(program_button, "label", "")) == "Change folder"
            assert targets_col is not None
            assert settings_col is not None
            assert str(getattr(app_instance.query_one("#setup-label-program-dir"), "renderable", "")) == (
                f"{program_dir.name}\n{program_dir}"
            )
            assert (
                str(getattr(app_instance.query_one("#setup-label-abb-dir"), "renderable", ""))
                == f"{abb_dir.name}\n{abb_dir}"
            )
            assert str(getattr(app_instance.query_one("#setup-label-other-dirs"), "renderable", "")) == (
                "No extra libraries"
            )
            assert str(getattr(app_instance.query_one("#setup-label-icf-dir"), "renderable", "")) == "Not configured"
            assert str(getattr(app_instance.query_one("#setup-label-mode"), "renderable", "")) == (
                "Draft mode\n.s and .l files"
            )

            targets_section = app_instance.query_one("#setup-targets-section")
            settings_section = app_instance.query_one("#setup-settings-section")
            assert targets_section.region.x < settings_section.region.x
            assert targets_col.region.width > 0
            assert settings_col.region.width > 0
            assert browse_button.region.x >= targets_col.region.x
            assert browse_button.region.x < settings_col.region.x
            # Remove is disabled when nothing is selected
            assert getattr(remove_button, "disabled", False) is True

    asyncio.run(_run())


def test_textual_setup_target_list_keeps_its_highlight_across_a_rebuild() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={"analyzed_programs_and_libraries": ["TargetA", "TargetB"]},
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            app_instance._selected_configured_target = "TargetB"
            app_instance._refresh_setup_target_list()
            await pilot.pause()

            list_view = app_instance.query_one("#setup-target-listview")
            assert list_view.index == 1

            # Adding a target rebuilds the list; the selection must survive it.
            app_instance._cfg["analyzed_programs_and_libraries"] = ["TargetA", "TargetB", "TargetC"]
            app_instance._refresh_setup_target_list()
            for _ in range(10):
                await pilot.pause()
                if list_view.index == 1:
                    break

            assert app_instance._selected_configured_target == "TargetB"
            assert list_view.index == 1
            assert app_instance.query_one("#setup-target-remove").disabled is False

    asyncio.run(_run())


def test_textual_project_picker_selects_the_first_project_after_mount(tmp_path: Path) -> None:
    for name in ("Alpha", "Beta"):
        (tmp_path / f"{name}.slproj").write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            assert screen._selected_path == tmp_path / "Alpha.slproj"
            assert screen.query_one("#project-picker-open").disabled is False
            assert screen.query_one("#project-picker-delete").disabled is False
            assert screen.query_one("#project-picker-list", app_textual_widgets_module._ListViewBase).index == 0

    asyncio.run(_run())


def test_textual_project_picker_lists_a_case_variant_suffix(tmp_path: Path) -> None:
    project = tmp_path / "Mixed.SLProj"
    project.write_text("{}", encoding="utf-8")

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        screen = app_textual_widgets_module._ProjectPickerScreen(projects_dir=tmp_path)

        async with app_instance.run_test() as pilot:
            app_instance.push_screen(screen)
            await pilot.pause()
            await pilot.pause()

            assert screen._selected_path == project
            assert screen.query_one("#project-picker-open").disabled is False

    asyncio.run(_run())


@pytest.mark.parametrize("action_name", ["_open_project_browser", "_new_project"])
def test_textual_managed_configuration_errors_are_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch,
    action_name: str,
) -> None:
    app_instance = make_textual_app(project=False)
    reports: list[tuple[str, str]] = []
    pushed: list[object] = []
    requests: list[object] = []

    def _unwritable() -> Path:
        raise PermissionError("permission denied")

    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", _unwritable)
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: reports.append((title, message)))
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append(screen))
    monkeypatch.setattr(app_instance, "present_request", lambda request, on_response_fn=None: requests.append(request))

    getattr(app_instance, action_name)()

    assert reports == [
        (
            "Configuration folder unavailable",
            "Could not open the configuration folder: permission denied",
        )
    ]
    assert pushed == []
    assert requests == []


def test_textual_project_picker_has_no_typed_path_or_browse_control() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test() as pilot:
            app_instance._open_project_browser()
            await pilot.pause()

            screen = app_instance.screen
            assert len(screen.query("#project-picker-path")) == 0
            assert len(screen.query("#project-picker-browse")) == 0

    asyncio.run(_run())


def test_textual_setup_hides_project_settings_when_no_configuration_is_open() -> None:
    async def _run() -> None:
        cfg = {
            "analyzed_programs_and_libraries": [],
            "program_dir": "/some/program/dir",
            "ABB_lib_dir": "/some/abb",
            "other_lib_dirs": ["/some/lib1"],
            "icf_dir": "/some/icf",
            "mode": "official",
        }
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg(cfg),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance._project_loaded() is False
            assert app_instance.query_one("#setup-settings-section").has_class("is-hidden") is True
            assert app_instance.query_one("#setup-targets-actions").has_class("is-hidden") is True
            for label_id in (
                "setup-label-program-dir",
                "setup-label-abb-dir",
                "setup-label-other-dirs",
                "setup-label-icf-dir",
            ):
                assert str(app_instance.query_one(f"#{label_id}", _CompatStatic).renderable) == ""

    asyncio.run(_run())


def test_textual_setup_shows_project_settings_when_a_project_is_loaded() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance._project_loaded() is True
            assert app_instance.query_one("#setup-settings-section").has_class("is-hidden") is False
            assert app_instance.query_one("#setup-targets-actions").has_class("is-hidden") is False
            assert app_instance.query_one("#setup-group-capacities") is not None
            assert app_instance.query_one("#setup-group-limits") is not None

    asyncio.run(_run())


def test_textual_setup_browse_filters_targets_by_mode_without_extensions(tmp_path: Path) -> None:
    async def _run() -> None:
        program_dir = tmp_path / "programs"
        abb_dir = tmp_path / "abb"
        program_dir.mkdir()
        abb_dir.mkdir()
        (program_dir / "TargetA.s").write_text("draft")
        (program_dir / "TargetA.l").write_text("deps")
        (abb_dir / "TargetA.x").write_text("official")
        (abb_dir / "Other.z").write_text("other")

        app_instance = make_textual_app(
            cfg={
                "analyzed_programs_and_libraries": [],
                "program_dir": str(program_dir),
                "ABB_lib_dir": str(abb_dir),
                "other_lib_dirs": [],
                "mode": "draft",
            }
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            browse_button = app_instance.query_one("#setup-target-browse")
            app_instance.on_button_pressed(Button.Pressed(browse_button))
            await pilot.pause()

            assert query_any_screen(app_instance, "#file-browser-dialog") is not None
            tree = query_any_screen(app_instance, "#file-browser-tree")
            assert tree is not None

            await pilot.pause(0.5)
            labels = [str(getattr(child, "label", "")) for child in tree.root.children]

            # Draft mode shows .s/.l targets as stems only, never the .x/.z files.
            assert "TargetA" in labels
            assert "TargetA.s" not in labels and "TargetA.l" not in labels
            assert "Other" not in labels

    asyncio.run(_run())


def test_textual_setup_target_button_click_adds_and_removes_target(tmp_path: Path) -> None:
    async def _run() -> None:
        program_dir = tmp_path / "programs"
        program_dir.mkdir()
        (program_dir / "TargetA.s").write_text("draft")

        cfg: dict[str, object] = {
            "analyzed_programs_and_libraries": [],
            "program_dir": str(program_dir),
            "ABB_lib_dir": "",
            "other_lib_dirs": [],
            "mode": "draft",
        }
        app_instance = app_textual.SattLintTextualApp(
            cfg=typed_cfg(cfg),
            summarize_targets_fn=lambda _cfg: "targets",
            save_config_fn=lambda _path, _cfg: None,
            config_path=None,
            quit_app_error=RuntimeError,
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()

            # Add target programmatically (file browser not testable in headless mode)
            app_instance._add_selected_setup_target("TargetA")
            await pilot.pause()

            assert cfg["analyzed_programs_and_libraries"] == ["TargetA"]

            # Select target via _selected_configured_target (simulating ListView highlight)
            app_instance._selected_configured_target = "TargetA"
            await pilot.pause()

            assert app_instance._selected_configured_target == "TargetA"

            # Click remove to remove the selected target
            remove_button = app_instance.query_one("#setup-target-remove", app_textual_widgets_module._ButtonBase)
            app_instance.on_button_pressed(app_textual_widgets_module._ButtonBase.Pressed(remove_button))
            await pilot.pause()

            assert cfg["analyzed_programs_and_libraries"] == []
            assert app_instance._selected_configured_target is None

    asyncio.run(_run())


def test_textual_setup_add_selected_target_marks_dirty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "TargetA.s").write_text("draft")

    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": [],
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg(cfg),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    messages: list[str] = []

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))
    app_instance._active_view = "setup"
    original_targets = cfg["analyzed_programs_and_libraries"]

    app_instance._add_selected_setup_target(None)

    assert cfg["analyzed_programs_and_libraries"] == ["TargetA"]
    assert cfg["analyzed_programs_and_libraries"] is not original_targets
    assert app_instance._dirty is True
    assert messages == ["Configuration could not be saved. The change stays in memory."]


def test_textual_setup_remove_selected_target_marks_dirty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "TargetA.s").write_text("draft")

    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": ["TargetA"],
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "mode": "draft",
    }
    app_instance = app_textual.SattLintTextualApp(
        cfg=typed_cfg(cfg),
        summarize_targets_fn=lambda _cfg: "targets",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )
    messages: list[str] = []

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))
    app_instance._active_view = "setup"
    original_targets = cfg["analyzed_programs_and_libraries"]

    app_instance._remove_selected_setup_target()

    assert cfg["analyzed_programs_and_libraries"] == []
    assert cfg["analyzed_programs_and_libraries"] is not original_targets
    assert app_instance._dirty is True
    assert messages == ["Configuration could not be saved. The change stays in memory."]


def test_textual_new_project_creates_configuration_from_the_entered_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "new-project-root"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "sattlint.config.get_projects_dir",
        lambda: projects_dir,
    )
    monkeypatch.chdir(tmp_path)

    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    def _capture_request(
        request: app_textual_shared_module.InteractionRequest, on_response_fn: object | None = None
    ) -> None:
        captured["request"] = request
        captured["callback"] = on_response_fn

    monkeypatch.setattr(app_instance, "present_request", _capture_request)

    app_instance._new_project()

    request = captured["request"]
    assert isinstance(request, app_textual_shared_module.InteractionRequest)
    assert request.kind == "prompt"
    assert request.default is None
    assert request.message == "Enter a name for the new configuration."
    assert str(projects_dir) in (request.note or "")

    callback = captured["callback"]
    assert callable(callback)
    callback("My Demo Project")

    project_file = projects_dir / "My Demo Project.slproj"
    assert project_file.is_file()
    scaffolded = load_project(project_file)
    assert scaffolded.data["slproj_version"] == 2
    assert scaffolded.data["string_capacities"] == {
        "identstring": 15,
        "tagstring": 30,
        "string": 40,
        "linestring": 80,
        "maxstring": 140,
    }
    assert app_instance._project is not None
    assert app_instance._project_loaded() is True
    assert app_instance._project_path == project_file
    assert app_instance._active_view == "setup"
    assert "Created configuration" in messages[0]
    assert str(project_file) in messages[0]

    # The entered name is the only input, so paths and extensions are rejected.
    callback("nested/My Demo")
    assert any("invalid" in message for message in messages)
    assert not (projects_dir / "nested" / "My Demo.slproj").exists()

    # Reject an existing configuration name.
    callback(None)
    callback("My Demo Project")
    assert any("already exists" in message for message in messages)


def test_textual_new_configuration_focuses_the_setup_add_button() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        async with app_instance.run_test() as pilot:
            app_instance._activate_view("setup")
            app_instance.call_after_refresh(app_instance._focus_setup_start_control)
            await pilot.pause()

            assert app_instance.focused is app_instance.query_one("#setup-target-browse", Button)

    asyncio.run(_run())


def test_textual_setup_change_autosaves_to_slproj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    external = tmp_path / "external-programs"
    external.mkdir()
    external_root = external.as_posix()

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: None)
    app_instance._active_view = "setup"

    app_instance._cfg["program_dir"] = external_root
    app_instance._mark_setup_changed("updated")

    assert app_instance._dirty is False
    saved = load_project(project_path)
    assert saved.data["program_dir"] == external_root
    assert saved.data["slproj_version"] == 2
    assert saved.data["string_capacities"] == {
        "identstring": 15,
        "tagstring": 30,
        "string": 40,
        "linestring": 80,
        "maxstring": 140,
    }
    assert saved.data["analyzers"] == []


def test_textual_setup_shows_the_five_string_capacities() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance.query_one("#setup-group-capacities") is not None
            labels = {
                key: str(app_instance.query_one(f"#setup-label-capacity-{key}").renderable)
                for key in STRING_CAPACITY_KEYS
            }
            assert labels == {
                "identstring": "15",
                "tagstring": "30",
                "string": "40",
                "linestring": "80",
                "maxstring": "140",
            }
            assert app_instance.query_one("#setup-edit-capacity-string").disabled is False

    asyncio.run(_run())


def test_textual_setup_string_capacity_button_opens_a_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )

    app_instance.on_button_pressed(Button.Pressed(Button("", id="setup-edit-capacity-linestring")))

    request = captured["request"]
    assert isinstance(request, app_textual_shared_module.InteractionRequest)
    assert request.kind == "prompt"
    assert request.numeric is True
    assert request.default == "80"
    assert request.message is not None
    assert "positive integer" in request.message


def test_textual_setup_string_capacity_edit_saves_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._prompt_string_capacity("string", label="string capacity")
    callback = captured["callback"]
    assert callable(callback)
    callback("25")

    assert errors == []
    saved = load_project(project_path)
    assert saved.data["string_capacities"] == {
        "identstring": 15,
        "tagstring": 30,
        "string": 25,
        "linestring": 80,
        "maxstring": 140,
    }


def test_textual_setup_string_capacity_edit_rejects_non_positive_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_string_capacity("string", label="string capacity")
    callback = captured["callback"]
    assert callable(callback)
    for raw_value in ("0", "-4", "not a number", ""):
        callback(raw_value)

    assert errors == [("Invalid value", "string capacity must be a positive integer.")] * 4
    saved = load_project(project_path)
    assert saved.data["string_capacities"]["string"] == 40


def test_textual_setup_shows_the_input_limits() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance.query_one("#setup-group-limits") is not None
            labels = {
                key: str(app_instance.query_one(f"#setup-label-limit-{key}").renderable)
                for key in ("source_byte_limit", "project_byte_limit")
            }
            assert labels == {
                "source_byte_limit": "32 MB",
                "project_byte_limit": "512 MB",
            }
            assert app_instance.query_one("#setup-edit-limit-source_byte_limit").disabled is False

    asyncio.run(_run())


def test_textual_setup_input_limit_label_shows_the_user_ceiling_when_clamped() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(
            cfg={
                "analyzed_programs_and_libraries": ["TargetA"],
                "analysis": {
                    "source_byte_limit": 128 * 1024 * 1024,
                    "source_byte_limit_ceiling": 32 * 1024 * 1024,
                },
            }
        )

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            label = str(app_instance.query_one("#setup-label-limit-source_byte_limit").renderable)
            assert label == "32 MB\nRequested 128 MB, user ceiling 32 MB"

    asyncio.run(_run())


def test_textual_setup_input_limit_button_opens_a_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )

    app_instance.on_button_pressed(Button.Pressed(Button("", id="setup-edit-limit-source_byte_limit")))

    request = captured["request"]
    assert isinstance(request, app_textual_shared_module.InteractionRequest)
    assert request.kind == "prompt"
    assert request.numeric is True
    assert request.default == "32"
    assert request.message is not None
    assert "positive whole number" in request.message
    assert "The user ceiling is 256 MB." in request.message


def test_textual_setup_number_prompt_opens_a_popup_over_the_view() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            app_instance.query_one("#setup-edit-limit-source_byte_limit").press()
            await pilot.pause()
            await pilot.pause()

            assert isinstance(app_instance.screen, app_textual_widgets_module._NumberPromptScreen)
            assert app_instance._interaction_pane is None
            assert app_instance.query_one("#interaction-host").has_class("active") is False
            dialog = app_instance.screen.query_one("#number-prompt-dialog")
            assert 0 < dialog.region.width < app_instance.screen.size.width
            assert (
                app_instance.screen.query_one("#number-prompt-input", app_textual_widgets_module._InputBase).value
                == "32"
            )

            await pilot.press("escape")
            await pilot.pause()

            assert app_instance._active_request is None
            assert app_instance._cfg.get("analysis") is None

    asyncio.run(_run())


def test_textual_setup_input_limit_edit_saves_the_project_and_omits_the_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(
        cfg={
            "analyzed_programs_and_libraries": ["TargetA"],
            "analysis": {
                "source_byte_limit": 32 * 1024 * 1024,
                "source_byte_limit_ceiling": 256 * 1024 * 1024,
            },
        }
    )
    assert app_instance._project is not None
    project_path = app_instance._project.path
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._prompt_input_limit("source_byte_limit", label="source file limit")
    callback = captured["callback"]
    assert callable(callback)
    callback("64")

    assert errors == []
    saved = load_project(project_path)
    assert saved.data["analysis"] == {"source_byte_limit": 67108864}


def test_textual_setup_input_limit_edit_rejects_non_positive_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_input_limit("source_byte_limit", label="source file limit")
    callback = captured["callback"]
    assert callable(callback)
    for raw_value in ("0", "-4", "not a number", ""):
        callback(raw_value)

    assert errors == [("Invalid value", "The source file limit must be a positive whole number of MB.")] * 4


def test_textual_setup_skips_the_input_limits_card_without_a_settings_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app()
        queried: list[str] = []

        async with app_instance.run_test() as pilot:
            await pilot.pause()

            def _no_match(selector: str, _expect_type: object = None) -> None:
                queried.append(selector)
                raise NoMatches("#setup-settings-col")

            monkeypatch.setattr(app_instance, "query_one", _no_match)

            app_instance._ensure_input_limits_editor()

            # Both the mount point and the missing column are checked, ending the mount.
            assert queried[-1] == "#setup-settings-col"

    asyncio.run(_run())


def test_textual_setup_input_limit_prompt_ignores_unknown_keys_and_a_busy_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    captured: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.append(request),
    )

    app_instance._prompt_input_limit("not_a_limit", label="unknown limit")
    assert captured == []

    app_instance._active_request = app_textual_shared_module.InteractionRequest(
        kind="prompt", numeric=True, title="Busy"
    )
    app_instance._prompt_input_limit("source_byte_limit", label="source file limit")

    assert captured == []


def test_textual_setup_input_limit_edit_ignores_the_unchanged_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    project_path = app_instance._project.path
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )

    app_instance._prompt_input_limit("source_byte_limit", label="source file limit")
    callback = captured["callback"]
    assert callable(callback)
    callback("32")

    saved = load_project(project_path)
    assert saved.data["analysis"] == {}


def test_textual_setup_input_limit_button_ignores_unknown_keys_and_unloaded_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(project=False)
    captured: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.append(request),
    )

    assert app_instance._handle_input_limit_button("setup-edit-limit-not_a_limit") is False
    assert app_instance._handle_input_limit_button("setup-edit-limit-source_byte_limit") is True
    assert captured == []


def test_textual_persist_project_keeps_capacities_and_analyzers() -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["TargetA"]})
    assert "string_capacities" not in app_instance._cfg
    app_instance._project.data["analyzers"] = ["variables", "sfc"]

    assert app_instance._persist_project() is True

    saved = load_project(app_instance._project.path)
    assert saved.data["slproj_version"] == 2
    assert saved.data["analyzers"] == ["variables", "sfc"]
    assert saved.data["string_capacities"] == {
        "identstring": 15,
        "tagstring": 30,
        "string": 40,
        "linestring": 80,
        "maxstring": 140,
    }


def test_textual_setup_save_failure_keeps_the_dirty_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    errors: list[str] = []

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append(f"{title}: {message}"))
    monkeypatch.setattr(
        app_textual_actions_module,
        "_save_slproj",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("read-only configuration")),
    )
    app_instance._active_view = "setup"

    app_instance._cfg["program_dir"] = "/some/program/dir"
    app_instance._mark_setup_changed("updated")

    assert app_instance._dirty is True
    assert errors == ["Failed to save configuration: Failed to save configuration: read-only configuration"]


def test_textual_setup_save_failure_reports_a_warning_not_success(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    statuses: list[tuple[str, str]] = []

    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_project_scan", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    monkeypatch.setattr(app_instance, "_report_error", lambda _title, _message: None)
    monkeypatch.setattr(
        app_instance,
        "set_status",
        lambda message, level="info": statuses.append((str(message), str(level))),
    )
    monkeypatch.setattr(
        app_textual_actions_module,
        "_save_slproj",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("read-only configuration")),
    )

    app_instance._cfg["program_dir"] = "/some/program/dir"
    app_instance._mark_setup_changed("updated")

    assert statuses == [("Configuration could not be saved. The change stays in memory.", "warning")]


def test_textual_setup_dir_choice_failure_reports_a_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app_instance = make_textual_app(project=False)
    statuses: list[tuple[str, str]] = []

    monkeypatch.setattr(app_instance, "_persist_project", lambda **_kwargs: False)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(
        app_instance,
        "set_status",
        lambda message, level="info": statuses.append((str(message), str(level))),
    )

    selected_dir = tmp_path / "libraries"
    selected_dir.mkdir()

    app_instance._apply_setup_dir_choice("ABB_lib_dir", selected_dir, label="ABB_lib_dir", is_list=False)

    assert app_instance._cfg["ABB_lib_dir"] == str(selected_dir)
    assert statuses == [("Configuration could not be saved. The change stays in memory.", "warning")]


def test_textual_open_project_loads_and_unlocks_views(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app_instance = make_textual_app(project=False)
    assert app_instance._project_loaded() is False

    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)

    project_dir = tmp_path / "opened-project"
    project = init_project(project_dir / ".slproj")
    project.data["analyzed_programs_and_libraries"] = ["TargetA"]

    app_instance._load_project_object(project)

    assert app_instance._project_loaded() is True
    assert app_instance._project_path == project.path
    assert app_instance._cfg["analyzed_programs_and_libraries"] == ["TargetA"]


def test_textual_open_project_refreshes_ast_cache_before_interaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refreshed_cfgs: list[object] = []
    app_instance = make_textual_app(
        project=False,
        ensure_ast_cache_fn=lambda _cfg, *, emit_output_fn=None: (
            refreshed_cfgs.append(_cfg),
            emit_output_fn("Checking AST cache for Demo") if emit_output_fn is not None else None,
            True,
        )[2],
    )

    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    project_dir = tmp_path / "opened-project"
    project = init_project(project_dir / ".slproj")
    project.data["analyzed_programs_and_libraries"] = ["TargetA"]

    app_instance._load_project_object(project)

    assert app_instance._ast_refresh_pending is True
    assert len(pushed) == 1
    screen, callback = pushed[0]
    assert isinstance(screen, app_textual_widgets_module._AstRefreshModalScreen)
    assert callable(callback)

    screen._refresh_fn(lambda _message: None)

    assert refreshed_cfgs == [app_instance._cfg]

    result = app_textual_widgets_module._AstRefreshModalResult(ok=True, output="Checking AST cache for Demo")
    callback(result)

    assert app_instance._ast_refresh_pending is False
    assert app_instance._interaction_locked() is False


def test_textual_open_project_without_targets_skips_ast_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_instance = make_textual_app(
        project=False,
        ensure_ast_cache_fn=lambda _cfg, *, emit_output_fn=None: True,
    )
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    pushed: list[tuple[Screen[object], Callable[[object], None] | None]] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append((screen, callback)))

    project_dir = tmp_path / "opened-project"
    project = init_project(project_dir / ".slproj")

    app_instance._load_project_object(project)

    assert pushed == []
    assert app_instance._ast_refresh_pending is False
    assert app_instance._interaction_locked() is False


def test_textual_setup_target_identity_merges_ascii_case_and_keeps_folding_apart() -> None:
    library_app = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Library"]})
    assert library_app._is_target_configured("library") is True
    assert library_app._is_target_configured("LIBRARY") is True
    assert library_app._is_target_configured("Other") is False

    folded_app = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Straße"]})
    assert folded_app._is_target_configured("STRASSE") is False


def test_textual_setup_remove_target_matches_identity_not_unicode_folding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Library"]})
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._remove_selected_setup_target("library")

    assert app_instance._cfg["analyzed_programs_and_libraries"] == []


def test_textual_setup_remove_target_keeps_unicode_folding_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Straße"]})
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(text))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(message))

    app_instance._remove_selected_setup_target("STRASSE")

    assert app_instance._cfg["analyzed_programs_and_libraries"] == ["Straße"]
    assert messages == ["Target 'STRASSE' is not currently configured."]


def test_textual_add_target_from_path_does_not_reannounce_an_unchanged_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    library_dir = tmp_path / "library"
    library_dir.mkdir()
    app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": [], "program_dir": str(library_dir)})
    marked: list[str] = []
    messages: list[str] = []
    monkeypatch.setattr(app_instance, "_mark_setup_changed", lambda message, **kwargs: marked.append(message))
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(str(message)))

    app_instance._add_target_from_path(library_dir)

    assert marked == []
    assert messages == [f"'{library_dir}' is already one of the configured folders."]


def test_textual_setup_prompt_rejects_a_folder_that_does_not_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, object] = {"analyzed_programs_and_libraries": [], "program_dir": ""}
    app_instance = make_textual_app(cfg=cfg, project=False)
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_setup_value("program_dir", label="program_dir")
    callback = captured["callback"]
    assert callable(callback)
    callback("/definitely/missing/folder")

    assert cfg["program_dir"] == ""
    assert errors == [("Invalid folder", "'/definitely/missing/folder' is not an existing folder.")]


def test_textual_open_configuration_menu_pushes_project_picker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    projects_dir = tmp_path / "pickable-projects"
    projects_dir.mkdir()
    for name in ("Alpha", "Beta"):
        (projects_dir / f"{name}.slproj").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", lambda: projects_dir)
    app_instance = make_textual_app()
    pushed: list[object] = []
    monkeypatch.setattr(app_instance, "push_screen", lambda screen, callback=None: pushed.append(screen))

    app_instance.on_button_pressed(Button.Pressed(Button("", id="menu-file-open-project")))
    assert len(pushed) == 1
    assert type(pushed[0]).__name__ == "_ProjectPickerScreenImpl"


def test_textual_open_configuration_auto_opens_the_only_saved_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "single-project"
    projects_dir.mkdir()
    project = init_project(projects_dir / "Solo.slproj")
    monkeypatch.setattr(app_textual_actions_module.config_module, "get_projects_dir", lambda: projects_dir)
    app_instance = make_textual_app()
    loaded: list[object] = []
    monkeypatch.setattr(app_instance, "_load_project_object", lambda value: loaded.append(value))
    monkeypatch.setattr(
        app_instance, "push_screen", lambda *_args, **_kwargs: pytest.fail("the picker should be skipped")
    )

    app_instance._open_project_browser()

    assert [getattr(value, "path", None) for value in loaded] == [project.path]
    assert app_instance._status_message == f"Opened configuration: {project.path.name}"


def test_textual_setup_analysis_settings_and_advanced_toggle() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert app_instance.query_one("#setup-edit-analysis-cyclomatic_module_threshold") is not None
            assert app_instance.query_one("#setup-edit-analysis-unsafe-default-tokens") is not None
            assert app_instance.query_one("#setup-group-layout").has_class("is-hidden") is True
            assert app_instance.query_one("#setup-group-limits").has_class("is-hidden") is True

            app_instance.query_one("#setup-toggle-advanced").press()
            await pilot.pause()

            assert app_instance.query_one("#setup-group-layout").has_class("is-hidden") is False
            assert app_instance.query_one("#setup-group-limits").has_class("is-hidden") is False
            assert app_instance.query_one("#setup-edit-analysis-module_grid") is not None
            assert app_instance.query_one("#setup-edit-limit-icf_file_limit") is not None

    asyncio.run(_run())


def test_textual_setup_analysis_threshold_saves_to_project(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    spec = next(
        spec
        for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS
        if spec.key == "cyclomatic_module_threshold"
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._prompt_analysis_setting(spec)
    callback = captured["callback"]
    assert callable(callback)
    callback("30")

    saved = load_project(app_instance._project.path)
    assert saved.data["analysis"]["cyclomatic_module_threshold"] == 30


def test_textual_setup_analysis_tokens_save_to_project(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    assert app_instance._project is not None
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._prompt_unsafe_default_tokens()
    callback = captured["callback"]
    assert callable(callback)
    callback("bypass, force")

    saved = load_project(app_instance._project.path)
    assert saved.data["analysis"]["unsafe_default_tokens"] == ["bypass", "force"]


def test_textual_settings_ceiling_saves_to_user_config(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._prompt_ceiling(
        "source_byte_limit_ceiling",
        "Source ceiling",
        64 * 1024 * 1024,
    )
    callback = captured["callback"]
    assert callable(callback)
    callback("128")

    saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
    assert saved_cfg["analysis"] == {"source_byte_limit_ceiling": 128 * 1024 * 1024}
    assert app_instance._app_only_cfg["analysis"] == {"source_byte_limit_ceiling": 128 * 1024 * 1024}


def test_textual_open_version_one_project_migrates_with_backup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / ".slproj"
    project_path.write_text(
        "\n".join(
            [
                "slproj_version = 1",
                "analyzed_programs_and_libraries = []",
                "analyzers = []",
                'mode = "official"',
                'program_dir = ""',
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
            ]
        ),
        encoding="utf-8",
    )
    project = load_project(project_path)
    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    messages: list[str] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_start_project_ast_refresh", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: messages.append(str(text)))
    monkeypatch.setattr(app_instance, "set_status", lambda message, level="info": messages.append(str(message)))

    app_instance._load_project_object(project)
    callback = captured["callback"]
    assert callable(callback)
    callback(True)

    migrated = load_project(project_path)
    assert migrated.data["slproj_version"] == 2
    assert (tmp_path / ".slproj.v1.bak").is_file()
    assert app_instance._migration_required is False
    assert any("Migrated configuration" in message for message in messages)


def test_textual_open_version_one_project_declined_is_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project_path = tmp_path / ".slproj"
    project_path.write_text(
        "\n".join(
            [
                "slproj_version = 1",
                "analyzed_programs_and_libraries = []",
                "analyzers = []",
                'mode = "official"',
                'program_dir = ""',
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
            ]
        ),
        encoding="utf-8",
    )
    project = load_project(project_path)
    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_clear_session_output", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_start_project_ast_refresh", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    monkeypatch.setattr(app_instance, "_report_error", lambda _title, _message: None)

    app_instance._load_project_object(project)
    callback = captured["callback"]
    assert callable(callback)
    callback(False)

    assert app_instance._migration_required is True
    assert app_instance._persist_project() is False
    assert load_project(project_path).data["slproj_version"] == 1


def test_textual_open_project_writes_warnings_and_scan_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / ".slproj"
    init_project(project_path)
    project = load_project(project_path)
    project = replace(project, warnings=("project warning",))
    project.data["analyzed_programs_and_libraries"] = ["MissingTarget"]

    async def _run() -> None:
        app_instance = make_textual_app(project=False)
        app_instance._start_project_ast_refresh = lambda: None

        async with app_instance.run_test() as pilot:
            app_instance._apply_loaded_project(project)
            await pilot.pause()

            output = app_instance.query_one("#output", app_textual_shared_module._SessionOutputLog).text
            assert "Warning: project warning" in output
            assert "Error:" in output
            assert "MissingTarget" in output

    asyncio.run(_run())


def test_textual_version_one_migration_failure_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / ".slproj"
    project_path.write_text(
        "\n".join(
            [
                "slproj_version = 1",
                "analyzed_programs_and_libraries = []",
                "analyzers = []",
                'mode = "official"',
                'program_dir = ""',
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
            ]
        ),
        encoding="utf-8",
    )
    project = load_project(project_path)
    app_instance = make_textual_app(project=False)
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    def _fail(_path: Path) -> None:
        raise ValueError("cannot migrate")

    monkeypatch.setattr(app_textual_actions_module, "_migrate_project", _fail)
    app_instance._load_project_object(project)
    callback = captured["callback"]
    assert callable(callback)
    callback(True)

    assert errors == [("Migration failed", "Failed to migrate configuration: cannot migrate")]
