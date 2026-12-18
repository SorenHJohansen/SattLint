# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOptionalMemberAccess=false, reportCallIssue=false
"""Textual Plugins view, install modal, and plugin management actions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

import sattlint.ui._app_textual_plugins as plugins_ui
from sattlint.plugins.models import (
    PluginAnalyzerInfo,
    PluginEntryPointInfo,
    PluginEnvironment,
    PluginOperationResult,
    PluginRecord,
    PluginSource,
    PluginVerificationResult,
    ResolutionPreview,
)
from sattlint.plugins.service import InstallOutcome, UpdateCheckOutcome
from tests.helpers import app_textual_support as support
from tests.helpers.app_textual_support import isolate_app_config_path, isolate_textual_projects

__all__ = ["isolate_app_config_path", "isolate_textual_projects"]


def _record(
    *,
    key: str = "fixture-plugin",
    distribution: str = "Fixture-Plugin",
    status: str = "active",
    enabled: bool = True,
    update_version: str = "",
) -> PluginRecord:
    return PluginRecord(
        distribution=distribution,
        distribution_key=key,
        version="1.0.0",
        summary="Fixture analyzers.",
        location="/venv/lib/site-packages",
        editable=False,
        source=PluginSource(kind="package-index", value=distribution),
        entry_points=(PluginEntryPointInfo(name="checks", value="fixture:register"),),
        analyzers=(
            PluginAnalyzerInfo(
                key="fixture-check",
                name="Fixture check",
                category="heuristic",
                description="Checks fixture conventions.",
                scope="per-target",
                version="1.0.0",
                settings_namespaces=("fixture-plugin",),
            ),
        ),
        settings_namespaces=("fixture-plugin",),
        status=status,  # type: ignore[arg-type]
        enabled=enabled,
        loaded=status == "active",
        update_version=update_version,
    )


def _environment(supported: bool = True) -> PluginEnvironment:
    return PluginEnvironment(
        executable="/venv/bin/python",
        python_version="3.13.1",
        site_packages="/venv/lib/python3.13/site-packages",
        environment_type="virtual environment",
        install_supported=supported,
        refusal_reason="" if supported else "system interpreter",
    )


def _preview(*, can_install: bool = True) -> ResolutionPreview:
    return ResolutionPreview(
        distribution="Fixture-Plugin",
        version="2.0.0",
        source=PluginSource(kind="package-index", value="fixture-plugin>=2"),
        required_dependencies=("dep>=1",),
        satisfied_dependencies=("ready==1.0",),
        install=("dep==1.0",),
        upgrade=("other: 1.0 -> 1.1",),
        downgrade=("older: 1.1 -> 1.0",),
        conflicts=() if can_install else ("conflict",),
        blocked_reasons=() if can_install else ("blocked reason",),
    )


def _outcome(*, ok: bool = True, verified: bool = True, key: str = "fixture-plugin") -> InstallOutcome:
    verification = (
        PluginVerificationResult(
            ok=verified,
            analyzers=_record().analyzers,
            errors=() if verified else ("verification failed",),
        )
        if ok
        else None
    )
    return InstallOutcome(
        result=PluginOperationResult(
            ok=ok,
            cancelled=False,
            output="installed",
            error="" if ok else "installer failed",
            changed_environment=ok,
        ),
        verification=verification,
        distribution_key=key,
    )


def test_plugin_rendering_helpers() -> None:
    preview = plugins_ui.render_resolution_preview(_preview())
    assert "Distribution: Fixture-Plugin 2.0.0" in preview
    assert "Required dependencies:" in preview
    assert "Already satisfied:" in preview
    assert "Would install:" in preview
    assert "Would upgrade:" in preview
    assert "Would downgrade:" in preview
    assert "Editable installation" not in preview

    blocked = plugins_ui.render_resolution_preview(_preview(can_install=False))
    assert "Conflicts:" in blocked
    assert "Blocked:" in blocked

    record = _record()
    collapsed = plugins_ui._plugins_detail_text(
        record,
        selected_keys={"fixture-check"},
        expanded=False,
    )
    assert "Expand details" in collapsed
    expanded = plugins_ui._plugins_detail_text(record, selected_keys={"fixture-check"}, expanded=True)
    assert "Entry points:" in expanded
    assert "Fixture check" in expanded
    assert "Selected in open configuration: yes" in expanded
    assert "[analysis.plugin_settings.fixture-plugin]" in expanded
    assert plugins_ui._plugins_detail_text(None, selected_keys=set(), expanded=True).startswith("Select a plugin")
    environment_text = plugins_ui._plugins_environment_text(_environment(supported=False))
    assert "Python environment: virtual environment" in environment_text
    assert "Plugin changes disabled" in environment_text
    assert "Fixture-Plugin 1.0.0 [Active]" in plugins_ui._plugins_row_text(record)


def test_plugin_mixin_row_detail_and_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        records = (_record(),)
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: records)
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            assert app_instance._active_view == "plugins"
            assert app_instance._plugins_selected_key == "fixture-plugin"
            detail = support.query_any_screen(app_instance, "#plugins-detail")
            assert "Fixture-Plugin" in str(detail.renderable)
            env_widget = support.query_any_screen(app_instance, "#plugins-environment")
            assert "/venv/bin/python" in str(env_widget.renderable)
            assert support.query_any_screen(app_instance, "#plugins-empty").has_class("is-hidden")

            app_instance._plugins_toggle_details()
            await pilot.pause()
            assert "Select Expand details" in str(support.query_any_screen(app_instance, "#plugins-detail").renderable)

            app_instance._plugins_select_index(None)
            app_instance._plugins_select_index(99)
            app_instance._plugins_select_index(0)
            app_instance._plugins_copy_environment_action()
            await pilot.pause()
            assert "Copied the Python environment path" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_mixin_empty_state_and_environment_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: ())
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            assert app_instance._plugins_selected_key is None
            assert not support.query_any_screen(app_instance, "#plugins-empty").has_class("is-hidden")
            app_instance._plugins_refresh_action()
            await pilot.pause()
            assert "Plugin inventory refreshed" in app_instance._status_message
            app_instance._plugins_copy_environment_action()
            await pilot.pause()
            app_instance._plugins_environment = None
            app_instance._plugins_copy_environment_action()

    asyncio.run(_run())


def test_plugin_mixin_install_finished_sets_restart_state(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        records = (_record(status="installed"),)
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: records)
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            result = plugins_ui._PluginInstallModalResult(
                outcome=_outcome(),
                request=plugins_ui.PluginInstallRequest(kind="package-index", value="fixture-plugin"),
                preview=_preview(),
            )
            plugins_ui._plugins_install_finished(app_instance, result)
            await pilot.pause()
            assert app_instance._plugins_restart_required is True
            assert "fixture-plugin" in app_instance._plugins_pending_restart_keys
            banner = support.query_any_screen(app_instance, "#plugins-restart-banner")
            assert not banner.has_class("is-hidden")
            assert "Plugins changed" in str(banner.renderable)

            plugins_ui._plugins_install_finished(app_instance, None)
            failed = plugins_ui._PluginInstallModalResult(
                outcome=_outcome(ok=False),
                request=result.request,
                preview=result.preview,
            )
            plugins_ui._plugins_install_finished(app_instance, failed)
            await pilot.pause()
            assert "installer failed" in app_instance._status_message

            verification_failed = plugins_ui._PluginInstallModalResult(
                outcome=_outcome(verified=False),
                request=result.request,
                preview=result.preview,
            )
            plugins_ui._plugins_install_finished(app_instance, verification_failed)
            await pilot.pause()
            assert "verification failed" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_mixin_disable_enable_and_remove_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        records = (_record(),)
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: records)
        state_calls: list[tuple[str, bool]] = []
        monkeypatch.setattr(
            plugins_ui.service,
            "set_plugin_disabled",
            lambda key, disabled: state_calls.append((key, disabled)) or object(),
        )
        monkeypatch.setattr(
            plugins_ui.service,
            "remove_plugin_record",
            lambda record: PluginOperationResult(True, False, "removed", changed_environment=True),
        )
        monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name: ())
        app_instance = support.make_textual_app()
        app_instance._project.data["analyzers"] = ["fixture-check", "variables"]
        app_instance._project.data["analysis"]["plugin_settings"] = {"fixture-plugin": {"x": 1}}
        app_instance._cfg["analysis"] = {"plugin_settings": {"fixture-plugin": {"x": 1}}}
        app_instance._analyze_selected_entry_ids = {"fixture-check"}
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_disable_action()
            await pilot.pause()
            request = app_instance._active_request
            assert request is not None
            app_instance._resolve_request(request, True)
            await pilot.pause()
            assert state_calls == [("fixture-plugin", True)]
            assert app_instance._plugins_restart_required is True

            choice = plugins_ui._PluginRemoveChoice(remove_analyzer_keys=True, remove_settings_namespaces=True)
            plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                choice,
                PluginOperationResult(True, False, "removed", changed_environment=True),
            )
            await pilot.pause()
            assert "fixture-plugin" not in app_instance._project.data["analyzers"]
            assert "fixture-plugin" not in app_instance._project.data["analysis"]["plugin_settings"]
            assert app_instance._plugins_pending_removed
            banner = support.query_any_screen(app_instance, "#plugins-restart-banner")
            assert not banner.has_class("is-hidden")

            cancelled = plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                choice,
                PluginOperationResult(False, True, ""),
            )
            del cancelled
            await pilot.pause()
            assert "cancelled" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_mixin_busy_guards_and_remove_reverse_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: (_record(),))
        monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name: ("other-plugin",))
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_remove_action()
            await pilot.pause()
            assert app_instance._error_modal_active is True
            assert any("required by: other-plugin" in line for line in app_instance._session_output_lines)
            app_instance._busy = True
            app_instance._plugins_install_action()
            app_instance._plugins_update_action()
            app_instance._plugins_check_updates_action()
            app_instance._plugins_disable_action()
            app_instance._plugins_remove_action()
            await pilot.pause()
            assert "Finish the current operation" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_install_modal_flows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(plugins_ui, "preview_plugin_install", lambda *a, **k: _preview())
    monkeypatch.setattr(plugins_ui, "install_plugin_from_request", lambda *a, **k: _outcome())
    results: list[object] = []

    async def _run() -> None:
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal(initial_kind="package-index", initial_value="fixture-plugin")
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-source-git")))
            assert modal._source_kind == "git"
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-source-wheel")))
            assert modal._source_kind == "wheel"
            modal.on_button_pressed(
                plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-source-local-directory"))
            )
            assert modal._source_kind == "local-directory"
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-source-package-index")))
            modal._editable_checkbox().value = True
            modal._confirm_checkbox().value = True
            modal._set_busy(False)
            assert modal.query_one("#plugin-confirm", plugins_ui.Checkbox).value is True
            modal._resolve_worker("package-index", "fixture-plugin", False, __import__("threading").Event())
            await pilot.pause()
            assert modal._preview is not None
            assert modal.query_one("#plugin-resolve", plugins_ui.Button).disabled is False
            modal._install_worker(
                plugins_ui.PluginInstallRequest(kind="package-index", value="fixture-plugin"),
                _preview(),
                __import__("threading").Event(),
            )
            await pilot.pause()
            await pilot.pause()
            assert results
            assert modal._dismiss_result is not None

    asyncio.run(_run())


def test_plugin_install_modal_failure_cancel_copy_and_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugins_ui, "preview_plugin_install", lambda *a, **k: _preview())
    monkeypatch.setattr(plugins_ui, "install_plugin_from_request", lambda *a, **k: _outcome(ok=False))

    async def _run() -> None:
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal(mode="update", record=_record(), initial_value="Fixture-Plugin")
            callback_results: list[object] = []
            app_instance.push_screen(modal, callback=callback_results.append)
            await pilot.pause()
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-source-git")))
            assert modal._source_kind == "package-index"
            modal._source_kind = "local-directory"
            modal._sync_source_controls()
            modal._input().value = "bad"
            pushed_screens: list[object] = []

            def _capture_push(screen: object, callback: object = None) -> None:
                pushed_screens.append((screen, callback))

            monkeypatch.setattr(app_instance, "push_screen", _capture_push)
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-browse")))
            modal._source_kind = "wheel"
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-browse")))
            modal._source_kind = "git"
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-browse")))
            assert len(pushed_screens) == 2
            _screen, callback = pushed_screens[0]  # type: ignore[misc]
            callback(Path("/tmp/plugin"))  # type: ignore[operator]
            assert modal._input().value == "/tmp/plugin"
            callback(None)  # type: ignore[operator]
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-copy-error")))
            modal._resolve_failed(RuntimeError("resolve failed"))
            assert "resolve failed" in modal._status_lines[-1]
            modal._install_exception(RuntimeError("install crash"))
            assert "install crash" in modal._status_lines[-1]
            modal._preview = _preview()
            modal._confirm_checkbox().value = True
            modal._install_finished(
                _outcome(ok=False), plugins_ui.PluginInstallRequest(kind="package-index", value="x"), _preview()
            )
            assert "installer failed" in modal._status_lines[-1]
            modal._install_finished(
                _outcome(verified=False), plugins_ui.PluginInstallRequest(kind="package-index", value="x"), _preview()
            )
            assert modal._dismiss_result is not None
            assert "verification failed" in modal._status_lines[-1]
            modal._busy = True
            modal._cancellation = __import__("threading").Event()
            modal.action_cancel()
            assert modal._cancellation.is_set()
            modal._busy = False
            modal.action_cancel()
            await pilot.pause()
            assert callback_results

    asyncio.run(_run())


def test_plugin_remove_modal_choices() -> None:
    async def _run() -> None:
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            record = _record()
            modal = plugins_ui._PluginRemoveModal(
                record=record,
                selected_analyzer_keys=("fixture-check",),
                owned_settings_namespaces=("fixture-plugin",),
                dependent_distributions=("other",),
            )
            results: list[object] = []
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            modal.query_one("#plugin-remove-analyzer-keys", plugins_ui.Checkbox).value = True
            modal.query_one("#plugin-remove-settings", plugins_ui.Checkbox).value = True
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-remove-confirm")))
            await pilot.pause()
            assert results == [plugins_ui._PluginRemoveChoice(True, True)]
            modal2 = plugins_ui._PluginRemoveModal(
                record=record,
                selected_analyzer_keys=(),
                owned_settings_namespaces=(),
                dependent_distributions=(),
            )
            app_instance.push_screen(modal2, callback=results.append)
            await pilot.pause()
            modal2.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-remove-cancel")))
            await pilot.pause()
            assert modal2._checked("#plugin-remove-settings") is False
            modal3 = plugins_ui._PluginRemoveModal(
                record=record,
                selected_analyzer_keys=(),
                owned_settings_namespaces=(),
                dependent_distributions=(),
            )
            app_instance.push_screen(modal3)
            await pilot.pause()
            modal3.action_cancel()
            modal3.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="no-such-button")))
            await pilot.pause()

    asyncio.run(_run())


def test_plugin_mixin_install_update_and_check_update_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        record = _record(update_version="2.0.0")

        def _inventory(**_kwargs: object) -> tuple[PluginRecord, ...]:
            return (record,)

        monkeypatch.setattr(plugins_ui, "build_inventory", _inventory)
        monkeypatch.setattr(
            plugins_ui.service,
            "check_updates",
            lambda records: UpdateCheckOutcome(updates=(("fixture-plugin", "2.0.0"),), errors=()),
        )
        app_instance = support.make_textual_app()
        pushed: list[object] = []
        callbacks: list[Callable[[object], None]] = []

        def _push(screen: object, callback: Callable[[object], None] | None = None) -> None:
            pushed.append(screen)
            assert callback is not None
            callbacks.append(callback)

        monkeypatch.setattr(app_instance, "push_screen", _push)
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_install_action()
            app_instance._plugins_update_action()
            await pilot.pause()
            assert len(pushed) == 2
            assert isinstance(pushed[0], plugins_ui._PluginInstallModal)
            assert isinstance(pushed[1], plugins_ui._PluginInstallModal)
            callbacks[0](None)
            app_instance._plugins_check_updates_action()
            await pilot.pause()
            plugins_ui._plugins_updates_finished(app_instance, UpdateCheckOutcome(updates=(), errors=("boom",)))
            plugins_ui._plugins_updates_finished(
                app_instance, UpdateCheckOutcome(updates=(("fixture-plugin", "2.0.0"),))
            )
            plugins_ui._plugins_updates_finished(app_instance, UpdateCheckOutcome())

            # Update action on a record with an unsupported source.
            git_record = _record()
            git_record = plugins_ui.PluginRecord(
                distribution=git_record.distribution,
                distribution_key=git_record.distribution_key,
                version=git_record.version,
                summary=git_record.summary,
                location=git_record.location,
                editable=False,
                source=PluginSource(kind="git", value="git+https://example.test/repo"),
                entry_points=git_record.entry_points,
                analyzers=git_record.analyzers,
                settings_namespaces=git_record.settings_namespaces,
                status="active",
                enabled=True,
                loaded=True,
            )
            app_instance._plugins_records = (git_record,)
            app_instance._plugins_update_action()
            assert "cannot be updated automatically" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_mixin_remove_action_and_operation_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: (_record(),))
        monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name: ())
        monkeypatch.setattr(
            plugins_ui.service,
            "remove_plugin_record",
            lambda record: PluginOperationResult(True, False, "removed", changed_environment=True),
        )
        app_instance = support.make_textual_app()
        pushed: list[object] = []
        callbacks: list[Callable[[object], None]] = []

        def _push(screen: object, callback: Callable[[object], None] | None = None) -> None:
            pushed.append(screen)
            if callback is not None:
                callbacks.append(callback)

        monkeypatch.setattr(app_instance, "push_screen", _push)
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_remove_action()
            await pilot.pause()
            assert pushed and isinstance(pushed[-1], plugins_ui._PluginRemoveModal)
            callbacks[-1](None)
            callbacks[-1](plugins_ui._PluginRemoveChoice(True, True))
            await pilot.pause()
            for _ in range(20):
                await pilot.pause()
                if not app_instance._plugins_operation_running:
                    break
            assert app_instance._plugins_restart_required is True

    asyncio.run(_run())


def test_plugin_mixin_busy_and_cancel_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: (_record(),))
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_pending_removed = []
            # Remove cancellation and failure paths.
            choice = plugins_ui._PluginRemoveChoice(False, False)
            plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                choice,
                PluginOperationResult(False, True, ""),
            )
            await pilot.pause()
            assert "cancelled" in app_instance._status_message
            app_instance._report_error = lambda title, message: setattr(app_instance, "_error_modal_active", True)
            plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                choice,
                PluginOperationResult(False, False, "", error="failed"),
            )
            await pilot.pause()
            assert app_instance._error_modal_active is True
            app_instance._plugins_operation_running = True
            app_instance._plugins_disable_action()
            app_instance._plugins_install_action()
            app_instance._plugins_update_action()
            app_instance._plugins_remove_action()
            app_instance._plugins_check_updates_action()
            assert app_instance._plugins_operation_running is True

    asyncio.run(_run())


def test_plugin_mixin_cleanup_without_project_and_persist_failures() -> None:
    async def _run() -> None:
        app_instance = support.make_textual_app()
        record = _record()
        saved_project = app_instance._project
        app_instance._project = None
        plugins_ui._plugins_remove_analyzer_keys_from_project(app_instance, record)
        plugins_ui._plugins_remove_settings_from_project(app_instance, record)
        app_instance._project = saved_project
        app_instance._cfg["analysis"] = {}
        app_instance._project.data["analysis"] = {}
        plugins_ui._plugins_remove_settings_from_project(app_instance, record)
        app_instance._project.data["analysis"]["plugin_settings"] = "not-a-table"
        plugins_ui._plugins_remove_settings_from_project(app_instance, record)
        app_instance._project.data["analysis"] = {"plugin_settings": {"fixture-plugin": {"x": 1}}}
        app_instance._cfg["analysis"] = {"plugin_settings": "not-a-table"}
        app_instance._persist_project = lambda: False
        plugins_ui._plugins_remove_settings_from_project(app_instance, record)
        assert "could not be saved" in app_instance._status_message
        app_instance._project.data["analyzers"] = ["fixture-check"]
        app_instance._project.data["analysis"] = {"plugin_settings": {"fixture-plugin": {"x": 1}}}
        plugins_ui._plugins_remove_analyzer_keys_from_project(app_instance, record)
        assert "could not be updated" in app_instance._status_message

    asyncio.run(_run())


def test_plugin_modal_helpers_and_thread_starts(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: PLR0915
    seen: list[str] = []
    monkeypatch.setattr(plugins_ui.service, "preview_install", lambda *a, **k: seen.append("preview") or _preview())
    monkeypatch.setattr(
        plugins_ui.service,
        "install_plugin_request",
        lambda *a, **k: seen.append("install") or _outcome(),
    )
    plugins_ui.preview_plugin_install("package-index", "x", editable=True)
    plugins_ui.install_plugin_from_request(
        plugins_ui.PluginInstallRequest(kind="package-index", value="x"),
        "Fixture-Plugin",
    )
    assert seen == ["preview", "install"]
    editable_preview = _preview()
    editable_preview = plugins_ui.ResolutionPreview(
        distribution=editable_preview.distribution,
        version=editable_preview.version,
        source=PluginSource(kind="local-directory", value="/tmp/src", editable=True),
    )
    assert "Editable installation: yes" in plugins_ui.render_resolution_preview(editable_preview)
    assert "Contributed analyzers: not verified yet." in plugins_ui._plugins_detail_text(
        _record_without_extras(),
        selected_keys=set(),
        expanded=True,
    )

    async def _run() -> None:  # noqa: PLR0915
        monkeypatch.setattr(plugins_ui, "preview_plugin_install", lambda *a, **k: _preview())
        monkeypatch.setattr(plugins_ui, "install_plugin_from_request", lambda *a, **k: _outcome())
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal(initial_value="fixture-plugin")
            app_instance.push_screen(modal)
            await pilot.pause()
            modal._append_status("")
            modal._busy = True
            modal._start_resolve()
            modal._busy = False
            modal._cancellation = None
            modal._busy = True
            modal.action_cancel()
            modal._busy = False
            modal._start_resolve()
            for _ in range(40):
                await pilot.pause()
                if not modal._busy:
                    break
            assert modal._preview is not None
            modal._confirm_checkbox().value = True
            modal._set_busy(False)
            modal._start_install()
            for _ in range(40):
                await pilot.pause()
                if modal._dismiss_result is not None:
                    break
            assert modal._dismiss_result is not None

            modal2 = plugins_ui._PluginInstallModal(initial_value="fixture-plugin")
            app_instance.push_screen(modal2)
            await pilot.pause()
            modal2._preview = _preview(can_install=False)
            modal2._resolve_finished(modal2._preview)
            assert "Resolution refused" in modal2._status_lines[-1]
            modal2._preview = _preview()
            modal2._input().value = ""
            modal2._confirm_checkbox().value = True
            modal2._start_install()
            assert "Resolution refused" in "\n".join(modal2._status_lines)
            modal2.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-resolve")))
            modal2.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-cancel")))
            await pilot.pause()

            def _raising_preview(*args: object, **kwargs: object) -> ResolutionPreview:
                raise plugins_ui.installer.PluginOperationError("preview broke")

            monkeypatch.setattr(plugins_ui, "preview_plugin_install", _raising_preview)
            modal3 = plugins_ui._PluginInstallModal(initial_value="x")
            app_instance.push_screen(modal3)
            await pilot.pause()
            modal3._resolve_worker("package-index", "x", False, __import__("threading").Event())
            await pilot.pause()
            assert "Resolution failed" in modal3._status_lines[-1]

            def _raising_install(*args: object, **kwargs: object) -> InstallOutcome:
                raise plugins_ui.installer.PluginOperationError("install broke")

            monkeypatch.setattr(plugins_ui, "install_plugin_from_request", _raising_install)
            modal3._install_worker(
                plugins_ui.PluginInstallRequest(kind="package-index", value="x"),
                _preview(),
                __import__("threading").Event(),
            )
            await pilot.pause()
            assert "Installation failed" in modal3._status_lines[-1]

            # Confirmation events and remaining button handlers.
            modal3._confirm_checkbox().value = True
            modal3._start_install()
            modal3._start_resolve()
            modal3.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-resolve")))
            modal3.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-confirm")))
            modal3.on_checkbox_changed(plugins_ui.Checkbox.Changed(modal3._confirm_checkbox(), True))
            modal3.on_checkbox_changed(plugins_ui.Checkbox.Changed(plugins_ui.Checkbox("x", id="other"), True))
            modal3.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="no-such-button")))

    asyncio.run(_run())


def _record_without_extras() -> PluginRecord:
    base = _record()
    return plugins_ui.PluginRecord(
        distribution=base.distribution,
        distribution_key=base.distribution_key,
        version=base.version,
        summary="",
        location="",
        editable=False,
        source=base.source,
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="failed",
        enabled=True,
        loaded=False,
        failure="broken entry",
    )


def test_plugin_mixin_remaining_action_branches(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: PLR0915
    async def _run() -> None:  # noqa: PLR0915
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        records = (_record(), _record(key="second-plugin", distribution="Second-Plugin"))
        monkeypatch.setattr(plugins_ui, "build_inventory", lambda **kwargs: records)
        app_instance = support.make_textual_app()
        app_instance._project.data["analysis"]["plugin_settings"] = {"fixture-plugin": {"x": 1}}
        pushed: list[tuple[object, object]] = []
        monkeypatch.setattr(
            app_instance,
            "push_screen",
            lambda screen, callback=None: pushed.append((screen, callback)),
        )
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            app_instance._plugins_select_index(1)
            assert app_instance._plugins_selected_key == "second-plugin"
            plugins_ui._plugins_refresh_detail(app_instance)
            app_instance._plugins_selected_key = "missing"
            plugins_ui._plugins_refresh_detail(app_instance)
            app_instance._plugins_selected_key = "fixture-plugin"

            # No selection guards.
            app_instance._plugins_records = ()
            app_instance._plugins_selected_key = None
            app_instance._plugins_update_action()
            app_instance._plugins_disable_action()
            app_instance._plugins_remove_action()
            app_instance._plugins_records = records
            app_instance._plugins_selected_key = "fixture-plugin"

            # Refresh busy guard.
            app_instance._busy = True
            app_instance._plugins_refresh_action()
            app_instance._busy = False

            # Failed disable confirmation and OSError.
            app_instance._plugins_disable_action()
            await pilot.pause()
            request = app_instance._active_request
            assert request is not None
            app_instance._resolve_request(request, False)
            await pilot.pause()
            await pilot.pause()
            app_instance._plugins_disable_action()
            await pilot.pause()
            request = app_instance._active_request
            assert request is not None
            monkeypatch.setattr(
                plugins_ui.service,
                "set_plugin_disabled",
                lambda key, disabled: (_ for _ in ()).throw(OSError("disk full")),
            )
            app_instance._report_error = lambda title, message: setattr(app_instance, "_error_modal_active", True)
            app_instance._resolve_request(request, True)
            await pilot.pause()
            await pilot.pause()
            assert app_instance._error_modal_active is True

            # Update modal callback invocation.
            monkeypatch.setattr(
                plugins_ui.service,
                "update_request_for",
                lambda record: plugins_ui.PluginInstallRequest(kind="package-index", value="x"),
            )
            app_instance._plugins_update_action()
            assert pushed
            callback = pushed[-1][1]
            assert callable(callback)
            callback(None)

            # Remove action passes owned namespaces and invokes callback.
            monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name: ())
            app_instance._plugins_remove_action()
            remove_modal = pushed[-1][0]
            assert isinstance(remove_modal, plugins_ui._PluginRemoveModal)
            assert remove_modal._owned_settings_namespaces == ("fixture-plugin",)
            pushed[-1][1](None)
            pushed[-1][1](plugins_ui._PluginRemoveChoice(False, False))
            for _ in range(20):
                await pilot.pause()
                if not app_instance._plugins_operation_running:
                    break

            # Project-less sequence selection.
            saved_project = app_instance._project
            app_instance._project = None
            plugins_ui._plugins_selected_analyzer_keys(app_instance, records[0])
            plugins_ui._plugins_owned_settings_namespaces(app_instance, records[0])
            app_instance._project = saved_project
            app_instance._project.data["analysis"] = "bad"  # type: ignore[assignment]
            plugins_ui._plugins_owned_settings_namespaces(app_instance, records[0])
            app_instance._project.data["analysis"] = {"plugin_settings": "bad"}  # type: ignore[assignment]
            plugins_ui._plugins_owned_settings_namespaces(app_instance, records[0])
            app_instance._project.data["analysis"] = {"plugin_settings": {}}
            plugins_ui._plugins_owned_settings_namespaces(app_instance, records[0])

            # Filtering with no analyzer keys.
            empty_record = plugins_ui.PluginRecord(
                distribution="Empty",
                distribution_key="empty",
                version="1",
                summary="",
                location="",
                editable=False,
                source=PluginSource(),
                entry_points=(),
                analyzers=(),
                settings_namespaces=(),
                status="installed",
                enabled=True,
                loaded=False,
            )
            app_instance._project.data["analyzers"] = ["fixture-check"]  # type: ignore[assignment]
            plugins_ui._plugins_remove_analyzer_keys_from_project(app_instance, empty_record)
            app_instance._plugins_restart_required = False
            plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                plugins_ui._PluginRemoveChoice(True, False),
                PluginOperationResult(True, False, "ok", changed_environment=True),
            )
            app_instance._plugins_restart_required = False
            plugins_ui._plugins_remove_finished(
                app_instance,
                _record(),
                plugins_ui._PluginRemoveChoice(False, True),
                PluginOperationResult(True, False, "ok", changed_environment=True),
            )

    asyncio.run(_run())


def test_analyze_view_plugin_analyzer_detail_and_restart_guards() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    async def _run() -> None:
        analyzers = [
            SimpleNamespace(
                key="plugin-check",
                name="Plugin check",
                description="Plugin analyzer.",
                category="heuristic",
                scope="per-run",
                plugin=SimpleNamespace(distribution="Fixture-Plugin", version="1.2.0"),
            )
        ]
        app_instance = support.make_textual_app(get_enabled_analyzers_fn=lambda: analyzers)
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+1")
            await pilot.pause()
            items = app_instance._available_analyzer_items()
            assert items[0].source == "Plugin (Fixture-Plugin 1.2.0)"
            assert items[0].scope == "per-run"
            detail = app_instance._analyzer_detail_renderable(items[0])
            assert "Source: Plugin (Fixture-Plugin 1.2.0)" in str(detail)
            app_instance._plugins_restart_required = True
            app_instance._run_selected_analyzers()
            assert "Restart SattLint" in app_instance._status_message
            app_instance._plugins_restart_required = False
            app_instance._plugins_operation_running = True
            app_instance._run_selected_analyzers()
            assert "Finish the plugin operation" in app_instance._status_message

    asyncio.run(_run())
