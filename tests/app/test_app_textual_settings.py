# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""App settings and review output directory."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast

import pytest
from textual.css.query import NoMatches

from sattlint import config as config_module
from sattlint import ui as app_textual
from sattlint.application.update_check import UpdateStatus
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
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.pause()
            await pilot.press("ctrl+4")
            await pilot.pause()

            assert app_instance._active_view == "settings"
            assert len(list(app_instance.query("#settings-browser .settings-group-box"))) >= 3
            assert app_instance.query_one("#settings-toggle-run-history") is not None
            assert app_instance.query_one("#settings-edit-run-history-limit") is not None
            assert app_instance.query_one("#settings-edit-output-retention") is not None
            assert app_instance.query_one("#settings-toggle-updates") is not None
            assert app_instance.query_one("#settings-check-updates") is not None
            assert app_instance.query_one("#settings-label-run-history") is not None

    asyncio.run(_run())


def test_textual_settings_view_shows_app_settings_and_edits_config() -> None:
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
    async def _run() -> None:
        cfg: dict[str, object] = {
            "analyzed_programs_and_libraries": ["TargetA"],
            "debug": False,
            "run_history": {"enabled": True, "limit": 50},
            "output": {"retention_lines": 4000},
        }
        app_instance = make_textual_app(cfg=cfg)

        async def _edit(button_id: str, input_value: str, section: str, subkey: str, expected: object) -> None:
            app_instance.query_one(f"#{button_id}").press()
            await pilot.pause()
            await pilot.pause()
            assert app_instance._active_request is not None
            assert type(app_instance.screen).__name__ == "_NumberPromptScreenImpl"
            app_instance.screen.query_one("#number-prompt-input").value = input_value
            app_instance.screen.query_one("#number-prompt-submit").press()
            await pilot.pause()
            assert cfg[section][subkey] == expected  # type: ignore[index]
            assert app_instance._dirty is False

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()

            await _edit("settings-edit-run-history-limit", "80", "run_history", "limit", 80)
            await _edit("settings-edit-output-retention", "2500", "output", "retention_lines", 2500)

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


def _isolate_settings_side_effects(
    app_instance: app_textual.SattLintTextualApp, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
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


def test_textual_app_save_failure_reports_a_warning_not_success(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    _isolate_settings_side_effects(app_instance, monkeypatch)
    statuses: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "set_status",
        lambda message, level="info": statuses.append((str(message), str(level))),
    )
    monkeypatch.setattr(
        config_module,
        "save_app_settings",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("read-only configuration")),
    )

    app_instance._mark_settings_changed("updated run history")

    assert statuses == [("App settings could not be saved: read-only configuration", "warning")]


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
    capacities = {"identstring": 12, "tagstring": 24, "string": 36, "linestring": 72, "maxstring": 120}
    cfg: dict[str, object] = {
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
    queried: list[str] = []
    after_refresh: list[object] = []

    def _missing(selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise NoMatches(f"no widget {selector}")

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
        monkeypatch.setattr(app_instance, "_interaction_locked", lambda: True)
    requested: list[object] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: requested.append(request),
    )

    assert app_instance._handle_string_capacity_button("setup-edit-capacity-string") is True
    assert requested == []


def test_textual_apply_output_retention_ignores_a_missing_output_widget() -> None:
    trimmed: list[bool] = []

    def _missing(selector: str, *_args: object, **_kwargs: object) -> object:
        raise NoMatches(f"no widget {selector}")

    host = SimpleNamespace(
        children=[object()],
        query_one=_missing,
        _trim_session_output_lines=lambda: trimmed.append(True) or 0,
    )

    app_textual_settings_module._apply_output_retention(cast(app_textual_settings_module._SettingsHost, host))

    assert trimmed == []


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
    captured: dict[str, object] = {}
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_instance,
        "present_request",
        lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
    )
    monkeypatch.setattr(app_instance, "_report_error", lambda title, message: errors.append((title, message)))

    app_instance._prompt_app_int("output", "retention_lines", label="session output retention")
    callback = captured["callback"]
    assert callable(callback)
    callback("0")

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
    cfg: dict[str, object] = {
        "analyzed_programs_and_libraries": ["TargetA"],
        "review": {"output_dir": stored},
    }
    app_instance = make_textual_app(cfg=cfg)
    captured: dict[str, object] = {}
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

    request = captured["request"]
    assert isinstance(request, app_textual_shared_module.InteractionRequest)
    assert request.default == expected_default
    callback = captured["callback"]
    assert callable(callback)
    callback(" /chosen/review ")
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
    cfg: dict[str, object] = {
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


def test_textual_settings_advanced_toggle_reveals_ceilings() -> None:
    async def _run() -> None:
        app_instance = make_textual_app()

        async with app_instance.run_test() as pilot:
            await pilot.press("ctrl+4")
            await pilot.pause()

            ceilings = app_instance.query_one("#settings-group-ceilings")
            assert ceilings.has_class("is-hidden") is True
            assert app_instance.query_one("#settings-toggle-updates") is not None

            app_instance.query_one("#settings-toggle-advanced").press()
            await pilot.pause()

            assert ceilings.has_class("is-hidden") is False
            assert app_instance.query_one("#settings-edit-ceiling-source_byte_limit_ceiling") is not None

    asyncio.run(_run())


def test_textual_update_checks_toggle_and_check_now(monkeypatch: pytest.MonkeyPatch) -> None:
    app_instance = make_textual_app()
    started: list[bool] = []
    monkeypatch.setattr(app_instance, "_start_update_check", lambda **_kwargs: started.append(True))
    monkeypatch.setattr(app_instance, "_refresh_summary", lambda: None)
    monkeypatch.setattr(app_instance, "_refresh_view", lambda: None)
    monkeypatch.setattr(app_instance, "_set_active_action", lambda _action_id: None)
    monkeypatch.setattr(app_instance, "_refresh_shell_state", lambda: None)
    monkeypatch.setattr(app_instance, "_write_output", lambda _text: None)

    app_instance._toggle_update_checks()
    assert app_instance._cfg["updates"]["enabled"] is False
    saved_cfg, _default_used = config_module.load_config(config_module.get_config_path())
    assert saved_cfg["updates"]["enabled"] is False

    app_instance._check_for_updates_now()
    assert started == [True]


def _settings_prompt_host(cfg: dict[str, object] | None = None) -> SimpleNamespace:
    captured: dict[str, object] = {}
    marked: list[str] = []
    errors: list[tuple[str, str]] = []
    app_only: dict[str, object] = {"analysis": {}}

    host = SimpleNamespace(
        _cfg=cfg if cfg is not None else {"analysis": {}},
        _active_request=None,
        _busy=False,
        _app_settings_unsaved=False,
        _show_advanced=False,
        _update_status=None,
        _edited_analysis_keys=set(),
        _app_only_cfg=app_only,
        present_request=lambda request, on_response_fn=None: captured.update(request=request, callback=on_response_fn),
        _mark_setup_changed=lambda message, **kwargs: marked.append(message),
        _mark_settings_changed=lambda message: marked.append(message),
        _report_error=lambda title, message: errors.append((title, message)),
        _project_loaded=lambda: True,
        _interaction_locked=lambda: False,
        _refresh_project_scan=lambda: None,
        _prompt_analysis_setting=lambda spec: captured.update(analysis_spec=spec),
        _prompt_unsafe_default_tokens=lambda: captured.update(tokens=True),
        _prompt_ceiling=lambda key, label, default: captured.update(ceiling=(key, label, default)),
        query_one=lambda *_args, **_kwargs: (_ for _ in ()).throw(NoMatches("missing")),
    )
    host._captured = captured
    host._marked = marked
    host._errors = errors
    return host


def test_icf_file_limit_prompt_uses_files_and_validates() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)

    app_textual_settings_module._prompt_input_limit(typed, "icf_file_limit", label="ICF file count")
    request = host._captured["request"]
    assert request.numeric is True
    assert request.default == "64"
    assert "whole number of files" in request.message

    callback = host._captured["callback"]
    callback("0")
    callback("not a number")
    callback("10")
    assert host._cfg["analysis"]["icf_file_limit"] == 10
    assert host._marked


def test_float_analysis_setting_uses_a_text_prompt_and_validates() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)
    spec = next(spec for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS if spec.key == "module_grid")

    app_textual_settings_module._prompt_analysis_setting(typed, spec)
    request = host._captured["request"]
    assert request.numeric is False
    callback = host._captured["callback"]
    callback("nan")
    callback("0.5")
    assert host._cfg["analysis"]["module_grid"] == 0.5


def test_int_analysis_setting_rejects_bad_values() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)
    spec = next(
        spec for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS if spec.key == "cyclomatic_step_threshold"
    )

    app_textual_settings_module._prompt_analysis_setting(typed, spec)
    callback = host._captured["callback"]
    callback("bad")
    callback("-1")
    callback("12")
    assert host._cfg["analysis"]["cyclomatic_step_threshold"] == 12


def test_unsafe_tokens_reject_an_empty_list() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)

    app_textual_settings_module._prompt_unsafe_default_tokens(typed)
    callback = host._captured["callback"]
    callback("")
    callback("alpha, beta")
    assert host._cfg["analysis"]["unsafe_default_tokens"] == ["alpha", "beta"]


def test_ceiling_prompt_validates_and_updates_app_settings() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)

    app_textual_settings_module._prompt_ceiling(typed, "source_byte_limit_ceiling", "Source ceiling", 64)
    callback = host._captured["callback"]
    callback("bad")
    callback("-1")
    callback("128")
    assert host._cfg["analysis"]["source_byte_limit_ceiling"] == 128 * 1024 * 1024
    assert host._app_only_cfg["analysis"]["source_byte_limit_ceiling"] == 128 * 1024 * 1024


def test_analysis_setting_button_routing_without_a_project() -> None:
    host = _settings_prompt_host()
    host._project_loaded = lambda: False
    typed = cast(app_textual_settings_module._SettingsHost, host)

    assert (
        app_textual_settings_module._handle_analysis_setting_button(typed, "setup-edit-analysis-unsafe-default-tokens")
        is True
    )
    assert (
        app_textual_settings_module._handle_analysis_setting_button(
            typed, "setup-edit-analysis-cyclomatic_step_threshold"
        )
        is True
    )
    assert (
        app_textual_settings_module._handle_analysis_setting_button(
            typed, "settings-edit-ceiling-source_byte_limit_ceiling"
        )
        is True
    )
    assert app_textual_settings_module._handle_analysis_setting_button(typed, "unknown") is False
    assert app_textual_settings_module._handle_analysis_setting_button(typed, "setup-edit-analysis-unknown") is False
    assert app_textual_settings_module._handle_analysis_setting_button(typed, "settings-edit-ceiling-unknown") is False


def test_ensure_analysis_editors_tolerate_missing_containers() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)

    app_textual_settings_module._ensure_analysis_settings_editor(typed)
    app_textual_settings_module._ensure_layout_settings_editor(typed)
    app_textual_settings_module._ensure_ceiling_editor(typed)
    app_textual_settings_module._refresh_analysis_setting_labels(typed)
    app_textual_settings_module._refresh_ceiling_labels(typed)

    # A missing container ends each editor path without marking or reporting a change.
    assert host._marked == []
    assert host._errors == []


def test_analysis_setting_value_defaults_for_wrong_types() -> None:
    host = _settings_prompt_host({"analysis": {"module_grid": True, "fan_in_out_threshold": "3"}})
    typed = cast(app_textual_settings_module._SettingsHost, host)
    grid = next(spec for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS if spec.key == "module_grid")
    fan = next(
        spec for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS if spec.key == "fan_in_out_threshold"
    )

    assert app_textual_settings_module._analysis_setting_value(typed, grid) == grid.default
    assert app_textual_settings_module._analysis_setting_value(typed, fan) == fan.default


def test_prompt_helpers_do_nothing_while_a_request_is_open() -> None:
    host = _settings_prompt_host()
    host._active_request = object()
    typed = cast(app_textual_settings_module._SettingsHost, host)
    spec = next(spec for spec in app_textual_settings_module._ANALYSIS_SETTING_SPECS if spec.key == "module_grid")

    app_textual_settings_module._prompt_analysis_setting(typed, spec)
    app_textual_settings_module._prompt_unsafe_default_tokens(typed)
    app_textual_settings_module._prompt_ceiling(typed, "source_byte_limit_ceiling", "Source ceiling", 64)
    assert host._captured == {}


def test_analysis_setting_buttons_open_the_editors_for_a_loaded_project() -> None:
    host = _settings_prompt_host()
    typed = cast(app_textual_settings_module._SettingsHost, host)

    assert (
        app_textual_settings_module._handle_analysis_setting_button(typed, "setup-edit-analysis-unsafe-default-tokens")
        is True
    )
    assert host._captured["tokens"] is True

    host._captured.clear()
    assert (
        app_textual_settings_module._handle_analysis_setting_button(
            typed, "setup-edit-analysis-cyclomatic_step_threshold"
        )
        is True
    )
    assert host._captured["analysis_spec"].key == "cyclomatic_step_threshold"

    host._captured.clear()
    host._active_request = object()
    assert (
        app_textual_settings_module._handle_analysis_setting_button(
            typed, "settings-edit-ceiling-source_byte_limit_ceiling"
        )
        is True
    )
    assert host._captured == {}


def test_refresh_settings_labels_covers_update_status_states(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Label:
        def __init__(self) -> None:
            self.value: object = ""

        def update(self, value: object) -> None:
            self.value = value

    labels: dict[str, _Label] = {}

    def _query(selector: str, _type: object) -> _Label:
        widget_id = selector.removeprefix("#")
        return labels.setdefault(widget_id, _Label())

    host = SimpleNamespace(
        _cfg={
            "run_history": {"enabled": True, "limit": 50},
            "output": {"retention_lines": 4000},
            "updates": {"enabled": True},
            "debug": False,
        },
        _update_status=None,
        query_one=_query,
    )
    typed = cast(app_textual_settings_module._SettingsHost, host)

    app_textual_settings_module._refresh_settings_labels(typed)
    assert "Not checked yet" in str(labels["settings-label-update-status"].value)

    host._update_status = UpdateStatus("2026.12.1", None, 1.0, False, "offline")
    app_textual_settings_module._refresh_settings_labels(typed)
    assert "Last check failed" in str(labels["settings-label-update-status"].value)

    host._update_status = UpdateStatus("2026.12.1", None, 1.0, False)
    app_textual_settings_module._refresh_settings_labels(typed)
    assert "2026.12.1" in str(labels["settings-label-update-status"].value)

    host._update_status = UpdateStatus("2026.12.1", "2026.12.2", 1.0, True)
    app_textual_settings_module._refresh_settings_labels(typed)
    assert "2026.12.2 available" in str(labels["settings-label-update-status"].value)

    host._update_status = UpdateStatus("2026.12.1", "2026.12.1", 1.0, False)
    app_textual_settings_module._refresh_settings_labels(typed)
    assert "Up to date" in str(labels["settings-label-update-status"].value)


def test_apply_output_retention_rebuilds_when_lines_were_trimmed() -> None:
    rebuilt: list[object] = []
    widget = object()
    host = SimpleNamespace(
        children=[object()],
        query_one=lambda *_args, **_kwargs: widget,
        _trim_session_output_lines=lambda: 3,
        _rebuild_output_widget=lambda value: rebuilt.append(value),
    )

    app_textual_settings_module._apply_output_retention(cast(app_textual_settings_module._SettingsHost, host))

    assert rebuilt == [widget]
