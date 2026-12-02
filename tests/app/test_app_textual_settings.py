# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""App settings and review output directory."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from sattlint import config as config_module
from sattlint import ui as app_textual
from sattlint.ui import _app_textual_settings as app_textual_settings_module
from sattlint.ui import _app_textual_shared as app_textual_shared_module
from tests.helpers.app_textual_support import (
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]


def test_textual_settings_layout_uses_vertical_cards() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+4")
            await pilot.pause()

            assert app_instance._active_view == "settings"
            assert len(list(app_instance.query("#settings-browser .settings-group-box"))) == 3
            assert len(list(app_instance.query("#settings-browser .settings-card-title"))) == 3
            assert len(list(app_instance.query("#settings-browser .settings-row"))) == 5
            assert app_instance.query_one("#settings-toggle-run-history") is not None
            assert app_instance.query_one("#settings-edit-run-history-limit") is not None
            assert app_instance.query_one("#settings-edit-output-retention") is not None
            assert app_instance.query_one("#settings-edit-review-output-dir") is not None
            assert app_instance.query_one("#settings-label-run-history") is not None

    asyncio.run(_run())


def test_textual_settings_view_shows_app_settings_and_edits_config() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    async def _run() -> None:
        cfg = {
            "analyzed_programs_and_libraries": ["TargetA"],
            "debug": False,
            "run_history": {"enabled": True, "limit": 50},
            "output": {"retention_lines": 4000},
        }
        app_instance = make_textual_app(cfg=cfg)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()

            assert app_instance._active_view == "settings"
            settings_browser = app_instance.query_one("#settings-browser")
            output_pane = app_instance.query_one("#output-pane")
            assert settings_browser.has_class("is-hidden") is False
            assert output_pane.has_class("is-hidden") is True
            assert str(app_instance.query_one("#settings-label-run-history").renderable).startswith("Enabled")
            assert "50" in str(app_instance.query_one("#settings-label-run-history-limit").renderable)
            assert str(app_instance.query_one("#settings-label-debug").renderable).startswith("Disabled")
            assert "4000" in str(app_instance.query_one("#settings-label-output-retention").renderable)

            app_instance._toggle_app_debug()
            await pilot.pause()

            assert cfg["debug"] is True
            assert app_instance._dirty is False
            assert str(app_instance.query_one("#settings-label-debug").renderable).startswith("Enabled")

    asyncio.run(_run())


def test_textual_settings_prompt_buttons_open_dialog_and_apply_values() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    async def _run() -> None:
        cfg: dict[str, Any] = {
            "analyzed_programs_and_libraries": ["TargetA"],
            "debug": False,
            "run_history": {"enabled": True, "limit": 50},
            "output": {"retention_lines": 4000},
        }
        app_instance = make_textual_app(cfg=cfg)

        async def _edit(button_id: str, input_value: str, section: str, subkey: str, expected: object) -> None:
            app_instance.query_one(f"#{button_id}").press()
            await pilot.pause()
            assert app_instance._active_request is not None
            app_instance.query_one("#interaction-input").value = input_value
            await pilot.click("#submit")
            await pilot.pause()
            assert cfg[section][subkey] == expected  # type: ignore[index]
            assert app_instance._dirty is False

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()

            await _edit("settings-edit-run-history-limit", "80", "run_history", "limit", 80)
            await _edit("settings-edit-output-retention", "2500", "output", "retention_lines", 2500)

    asyncio.run(_run())


def test_textual_review_output_dir_button_opens_folder_picker() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    async def _run() -> None:
        app_instance = make_textual_app()
        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()
            app_instance.query_one("#settings-edit-review-output-dir").press()
            await pilot.pause()
            assert type(app_instance.screen).__name__ == "_FileBrowserScreenImpl"

    asyncio.run(_run())


def test_textual_settings_change_autosaves_to_app_config(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda text: None)

    app_instance._cfg["run_history"] = {"enabled": True, "limit": 80}
    app_instance._mark_settings_changed("updated run history")

    assert app_instance._dirty is False
    saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
    assert saved_cfg["run_history"]["limit"] == 80
    assert saved_cfg["run_history"]["enabled"] is True


def _isolate_settings_side_effects(app_instance: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Keep an app-settings save from touching widgets that are not mounted."""
    errors: list[str] = []
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append(f"{title}: {message}"))
    return errors


def test_textual_app_save_keeps_unsaved_project_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    _isolate_settings_side_effects(app_instance, monkeypatch)

    app_instance._dirty = True
    app_instance._cfg["run_history"] = {"enabled": True, "limit": 80}
    app_instance._mark_settings_changed("updated run history")

    assert app_instance._dirty is True
    saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
    assert saved_cfg["run_history"]["limit"] == 80


def test_textual_app_save_failure_keeps_unsaved_project_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    errors = _isolate_settings_side_effects(app_instance, monkeypatch)
    monkeypatch.setattr(
        config_module,
        "save_app_settings",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("read-only configuration")),
    )

    app_instance._dirty = True
    app_instance._mark_settings_changed("updated run history")

    assert app_instance._dirty is True
    assert errors == ["Save failed: App settings could not be saved: read-only configuration"]


def test_textual_app_save_flag_clears_only_after_its_own_success(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    _isolate_settings_side_effects(app_instance, monkeypatch)
    failing = True

    def _save(*_args: object, **_kwargs: object) -> None:
        if failing:
            raise OSError("read-only configuration")

    monkeypatch.setattr(config_module, "save_app_settings", _save)

    app_instance._mark_settings_changed("first attempt")
    assert app_instance._dirty is True

    failing = False
    app_instance._mark_settings_changed("second attempt")
    assert app_instance._dirty is False


def test_textual_setup_capacity_card_shows_configured_values_and_stays_single() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    capacities = {"identstring": 12, "tagstring": 24, "string": 36, "linestring": 72, "maxstring": 120}
    cfg: dict[str, Any] = {
        "analyzed_programs_and_libraries": ["TargetA"],
        "string_capacities": dict(capacities),
    }

    async def _run() -> None:
        app_instance = make_textual_app(cfg=cfg)

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert len(list(app_instance.query("#setup-group-capacities"))) == 1
            assert {
                key: str(app_instance.query_one(f"#setup-label-capacity-{key}").renderable) for key in capacities
            } == {key: str(value) for key, value in capacities.items()}

            # Leaving and re-entering the view reuses the mounted card instead
            # of appending a second copy.
            await pilot.press("ctrl+4")
            await pilot.pause()
            await pilot.press("ctrl+3")
            await pilot.pause()

            assert len(list(app_instance.query("#setup-group-capacities"))) == 1
            assert str(app_instance.query_one("#setup-label-capacity-string").renderable) == "36"

    asyncio.run(_run())


def test_textual_capacity_editor_does_nothing_without_the_settings_column() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    queried: list[str] = []
    after_refresh: list[object] = []

    def _missing(selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise app_textual_shared_module._TEXTUAL_QUERY_ERRORS[0](f"no widget {selector}")

    host = SimpleNamespace(
        _cfg={},
        query_one=_missing,
        call_after_refresh=lambda callback: after_refresh.append(callback),
    )

    app_textual_settings_module._ensure_string_capacity_editor(cast(app_textual_settings_module._SettingsHost, host))

    assert queried == ["#setup-group-capacities", "#setup-settings-col"]
    assert after_refresh == []


def test_textual_prompt_string_capacity_ignores_press_while_a_request_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    requested: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: requested.append(request),
    )
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", title="Existing")

    app_instance._prompt_string_capacity("string", label="string capacity")

    assert requested == []
    assert "string_capacities" not in app_instance._cfg


def test_textual_capacity_button_rejects_an_unknown_capacity_key() -> None:
    app_instance = make_textual_app()

    assert app_instance._handle_string_capacity_button("setup-edit-capacity-bogus") is False


@pytest.mark.parametrize("mode", ["no-project", "interaction-locked"])
def test_textual_capacity_button_consumes_press_when_nothing_can_be_edited(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    if mode == "no-project":
        app_instance = make_textual_app(project=False)
    else:
        app_instance = make_textual_app()
        app_instance._ast_refresh_pending = True
    requested: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: requested.append(request),
    )

    assert app_instance._handle_string_capacity_button("setup-edit-capacity-string") is True
    assert requested == []


def test_textual_apply_output_retention_ignores_a_missing_output_widget() -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    trimmed: list[bool] = []

    def _missing(selector: str, *_args: object, **_kwargs: object) -> object:
        raise app_textual_shared_module._TEXTUAL_QUERY_ERRORS[0](f"no widget {selector}")

    host = SimpleNamespace(
        children=[object()],
        query_one=_missing,
        _trim_session_output_lines=lambda: trimmed.append(True) or 0,
    )

    app_textual_settings_module._apply_output_retention(cast(app_textual_settings_module._SettingsHost, host))

    assert trimmed == []


def test_textual_review_output_picker_cancel_keeps_the_configured_folder(tmp_path: Path) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()
            app_instance.query_one("#settings-edit-review-output-dir").press()
            await pilot.pause()

            picker = app_instance.screen
            assert type(picker).__name__ == "_FileBrowserScreenImpl"
            picker.dismiss(None)
            await pilot.pause()

            assert "review" not in app_instance._cfg
            saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
            assert saved_cfg.get("review", {}).get("output_dir", "") == ""

    asyncio.run(_run())


def test_textual_review_output_picker_stores_the_chosen_folder(tmp_path: Path) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    target = tmp_path / "review output"

    async def _run() -> None:
        target.mkdir()
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()
            app_instance.query_one("#settings-edit-review-output-dir").press()
            await pilot.pause()

            picker = app_instance.screen
            assert type(picker).__name__ == "_FileBrowserScreenImpl"
            picker.dismiss(target)
            await pilot.pause()

            assert app_instance._cfg["review"]["output_dir"] == str(target)
            saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
            assert saved_cfg["review"]["output_dir"] == str(target)
            assert str(target) in str(app_instance.query_one("#settings-label-review-output-dir").renderable)

    asyncio.run(_run())


def test_textual_review_output_button_falls_back_to_a_text_prompt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if not app_textual.has_textual():
        pytest.skip("Textual not installed")

    monkeypatch.setattr(app_textual_settings_module, "_TEXTUAL_DIRECTORY_TREE", None)
    target = tmp_path / "typed-review"

    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()
            app_instance.query_one("#settings-edit-review-output-dir").press()
            await pilot.pause()

            request = app_instance._active_request
            assert request is not None
            assert request.title == "Set review output folder"
            assert type(app_instance.screen).__name__ != "_FileBrowserScreenImpl"

            app_instance.query_one("#interaction-input").value = str(target)
            await pilot.click("#submit")
            await pilot.pause()

            assert app_instance._cfg["review"]["output_dir"] == str(target)
            saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
            assert saved_cfg["review"]["output_dir"] == str(target)

    asyncio.run(_run())


def test_textual_prompt_app_int_ignores_a_press_while_a_request_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"output": {"retention_lines": 4000}})
    requested: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: requested.append(request),
    )
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", title="Existing")

    app_instance._prompt_app_int("output", "retention_lines", label="session output retention")

    assert requested == []


def test_textual_prompt_app_int_rejects_a_non_positive_response(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app(cfg={"output": {"retention_lines": 4000}})
    captured: dict[str, Any] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_app_int("output", "retention_lines", label="session output retention")
    captured["callback"]("0")

    assert errors == [("Invalid value", "session output retention must be a positive integer.")]
    assert app_instance._cfg["output"]["retention_lines"] == 4000


def test_textual_prompt_app_int_async_ignores_a_press_while_a_request_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app(cfg={"run_history": {"enabled": True, "limit": 50}})
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", title="Existing")
    requested: list[object] = []

    async def _present(request: object) -> object:
        requested.append(request)
        return "10"

    monkeypatch.setattr(app_instance, "present_request_async", _present)

    async def _run() -> None:
        await app_instance._prompt_app_int_async("run_history", "limit", label="keep last N runs")

    asyncio.run(_run())

    assert requested == []


@pytest.mark.parametrize(
    ("response", "expected_error"),
    [
        ("not a number", "keep last N runs must be a positive integer."),
        ("0", "keep last N runs must be a positive integer."),
    ],
)
def test_textual_prompt_app_int_async_rejects_an_unusable_response(
    monkeypatch: pytest.MonkeyPatch,
    response: str,
    expected_error: str,
) -> None:
    app_instance = make_textual_app(cfg={"run_history": {"enabled": True, "limit": 50}})
    errors: list[tuple[str, str]] = []

    async def _present(_request: object) -> object:
        return response

    monkeypatch.setattr(app_instance, "present_request_async", _present)
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    async def _run() -> None:
        await app_instance._prompt_app_int_async("run_history", "limit", label="keep last N runs")

    asyncio.run(_run())

    assert errors == [("Invalid value", expected_error)]
    assert app_instance._cfg["run_history"]["limit"] == 50


@pytest.mark.parametrize(("stored", "expected_default"), [(None, ""), ("/configured/review", "/configured/review")])
def test_textual_queue_app_text_prompt_falls_back_to_the_sync_prompt(
    monkeypatch: pytest.MonkeyPatch,
    stored: object,
    expected_default: str,
) -> None:
    cfg: dict[str, Any] = {
        "analyzed_programs_and_libraries": ["TargetA"],
        "review": {"output_dir": stored},
    }
    app_instance = make_textual_app(cfg=cfg)
    captured: dict[str, Any] = {}
    messages: list[str] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_mark_settings_changed", lambda message: messages.append(message))

    app_instance._queue_app_text_prompt(
        "review",
        "output_dir",
        label="review output folder",
        message="Enter a folder.",
    )

    assert captured["request"].default == expected_default
    captured["callback"](" /chosen/review ")
    assert app_instance._cfg["review"]["output_dir"] == "/chosen/review"
    assert messages == ["Updated review output folder."]


def test_textual_prompt_app_text_ignores_a_press_while_a_request_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    requested: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: requested.append(request),
    )
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", title="Existing")

    app_instance._prompt_app_text("review", "output_dir", label="review output folder", message="Enter a folder.")

    assert requested == []


@pytest.mark.parametrize(("stored", "expected_default"), [(None, ""), ("/configured/review", "/configured/review")])
def test_textual_prompt_app_text_async_uses_the_stored_value_as_default(
    monkeypatch: pytest.MonkeyPatch,
    stored: object,
    expected_default: str,
) -> None:
    cfg: dict[str, Any] = {
        "analyzed_programs_and_libraries": ["TargetA"],
        "review": {"output_dir": stored},
    }
    app_instance = make_textual_app(cfg=cfg)
    seen: list[app_textual_shared_module.InteractionRequest] = []
    messages: list[str] = []

    async def _present(request: app_textual_shared_module.InteractionRequest) -> object:
        seen.append(request)
        return " /chosen/review "

    monkeypatch.setattr(app_instance, "present_request_async", _present)
    monkeypatch.setattr(app_instance, "_mark_settings_changed", lambda message: messages.append(message))

    async def _run() -> None:
        await app_instance._prompt_app_text_async(
            "review",
            "output_dir",
            label="review output folder",
            message="Enter a folder.",
        )

    asyncio.run(_run())

    assert [request.default for request in seen] == [expected_default]
    assert app_instance._cfg["review"]["output_dir"] == "/chosen/review"
    assert messages == ["Updated review output folder."]


def test_textual_prompt_app_text_async_ignores_a_press_while_a_request_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_instance = make_textual_app()
    app_instance._active_request = app_textual_shared_module.InteractionRequest(kind="prompt", title="Existing")
    requested: list[object] = []

    async def _present(request: object) -> object:
        requested.append(request)
        return "value"

    monkeypatch.setattr(app_instance, "present_request_async", _present)
    _isolate_settings_side_effects(app_instance, monkeypatch)

    async def _run() -> None:
        await app_instance._prompt_app_text_async(
            "review",
            "output_dir",
            label="review output folder",
            message="Enter a folder.",
        )

    asyncio.run(_run())

    assert requested == []
    assert "review" not in app_instance._cfg
