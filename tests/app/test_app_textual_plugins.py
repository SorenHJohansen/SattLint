# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOptionalMemberAccess=false, reportCallIssue=false
"""Textual Plugins view, install modal, and plugin management actions."""

from __future__ import annotations

import asyncio
import threading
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


class _WorkerInstallModal(plugins_ui._PluginInstallModal):
    def __init__(self, *, mode: str = "install", record: PluginRecord | None = None) -> None:
        super().__init__(mode=mode, record=record)
        self.results: list[plugins_ui._PluginInstallModalResult] = []

    def _call_on_ui[ReturnT](self, callback: Callable[..., ReturnT], *args: object, **kwargs: object) -> None:
        callback(*args, **kwargs)

    def _finish_operation(self, result: plugins_ui._PluginInstallModalResult) -> None:
        self.results.append(result)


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


def test_plugin_rendering_helpers() -> None:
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
    assert "Contributed analyzers: not verified yet." in plugins_ui._plugins_detail_text(
        _record_without_extras(),
        selected_keys=set(),
        expanded=True,
    )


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

    asyncio.run(_run())


def test_plugin_mixin_install_finished_sets_restart_state(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: PLR0915
    inventory_calls = 0

    def _inventory(**_kwargs: object) -> tuple[PluginRecord, ...]:
        nonlocal inventory_calls
        inventory_calls += 1
        return (_record(),)

    async def _run() -> None:
        monkeypatch.setattr(plugins_ui, "detect_environment", lambda: _environment())
        monkeypatch.setattr(plugins_ui, "build_inventory", _inventory)
        app_instance = support.make_textual_app()
        pushed: list[object] = []

        def _push(screen: object, callback: Callable[[object], None] | None = None) -> None:
            del callback
            pushed.append(screen)

        monkeypatch.setattr(app_instance, "push_screen", _push)
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+6")
            await pilot.pause()
            result = plugins_ui._PluginInstallModalResult(
                ok=True,
                title="Plugin installed",
                message="Plugin installed. Restart SattLint before running another analysis.",
                output="installed",
                outcome=_outcome(),
                environment_changed=True,
            )
            plugins_ui._plugins_install_finished(app_instance, result)
            await pilot.pause()
            assert app_instance._plugins_restart_required is True
            assert "fixture-plugin" in app_instance._plugins_pending_restart_keys
            banner = support.query_any_screen(app_instance, "#plugins-restart-banner")
            assert not banner.has_class("is-hidden")
            assert "Plugins changed" in str(banner.renderable)
            assert isinstance(pushed[-1], plugins_ui._PluginResultModal)
            assert pushed[-1]._ok is True
            assert "Restart SattLint" in pushed[-1]._message

            plugins_ui._plugins_install_finished(app_instance, None)
            fresh_calls = inventory_calls
            failed = plugins_ui._PluginInstallModalResult(
                ok=False,
                title="Installation failed",
                message="installer failed",
                output="log",
                environment_changed=False,
            )
            plugins_ui._plugins_install_finished(app_instance, failed)
            await pilot.pause()
            assert "installer failed" in app_instance._status_message
            assert app_instance._status_message_level == "error"
            assert pushed[-1]._ok is False
            assert inventory_calls == fresh_calls

            failed_outcome = plugins_ui._PluginInstallModalResult(
                ok=False,
                title="Installation failed",
                message="attempt failed",
                output="log",
                outcome=_outcome(ok=False),
                environment_changed=False,
            )
            plugins_ui._plugins_install_finished(app_instance, failed_outcome)
            await pilot.pause()
            assert inventory_calls > fresh_calls
            fresh_calls = inventory_calls
            cancelled_outcome = InstallOutcome(
                result=PluginOperationResult(False, True, "partial", error="cancelled"),
                verification=None,
                distribution_key="fixture-plugin",
            )
            cancelled = plugins_ui._PluginInstallModalResult(
                ok=False,
                title="Installation cancelled",
                message="cancelled",
                output="partial",
                outcome=cancelled_outcome,
                environment_changed=True,
            )
            plugins_ui._plugins_install_finished(app_instance, cancelled)
            await pilot.pause()
            assert inventory_calls > fresh_calls
            assert app_instance._status_message_level == "warning"
            assert isinstance(pushed[-1], plugins_ui._PluginResultModal)
            assert pushed[-1]._title == "Installation cancelled"

            verification_failed = plugins_ui._PluginInstallModalResult(
                ok=False,
                title="Plugin verification failed",
                message="verification failed",
                outcome=_outcome(verified=False),
                environment_changed=True,
            )
            plugins_ui._plugins_install_finished(app_instance, verification_failed)
            await pilot.pause()
            assert isinstance(pushed[-1], plugins_ui._PluginResultModal)
            assert pushed[-1]._ok is False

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
        monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name, requirements=None: ())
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


def test_plugin_install_modal_successful_source_flows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # noqa: PLR0915
    seen: list[str] = []

    def _install(source: str, **kwargs: object) -> InstallOutcome:
        del kwargs
        seen.append(source)
        return _outcome()

    monkeypatch.setattr(plugins_ui, "install_plugin_source", _install)

    async def _run() -> None:
        app_instance = support.make_textual_app()
        results: list[object] = []
        directory_source = str(tmp_path / "fixture-1.0.0")
        git_source = "https://github.com/example/analyzers@v1"
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal()
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            assert modal.query_one("#plugin-install-confirm", plugins_ui.Button).disabled is True
            modal._start_operation()  # no source selected
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-confirm")))
            assert results == []

            modal._source_input().value = directory_source
            await pilot.pause()
            assert modal.query_one("#plugin-install-confirm", plugins_ui.Button).disabled is False
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-cancel")))
            await pilot.pause()
            assert modal not in app_instance.screen_stack

            # A fresh modal installs a local source through Enter on the input.
            modal2 = plugins_ui._PluginInstallModal()
            results2: list[object] = []
            app_instance.push_screen(modal2, callback=results2.append)
            await pilot.pause()
            modal2._source_input().value = directory_source
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(40):
                await pilot.pause()
                if results2:
                    break
            assert results2
            result = results2[0]
            assert isinstance(result, plugins_ui._PluginInstallModalResult)
            assert result.ok is True
            assert result.environment_changed is True
            assert "Contributed analyzers: fixture-check. Restart SattLint" in result.message

            # A fresh modal installs a Git URL through the Install button.
            modal3 = plugins_ui._PluginInstallModal()
            results3: list[object] = []
            app_instance.push_screen(modal3, callback=results3.append)
            await pilot.pause()
            modal3._source_input().value = git_source
            await pilot.pause()
            modal3.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-confirm")))
            for _ in range(40):
                await pilot.pause()
                if results3:
                    break
            assert results3
            assert isinstance(results3[0], plugins_ui._PluginInstallModalResult)
            assert results3[0].ok is True
            assert seen == [directory_source, git_source]

    asyncio.run(_run())


def test_plugin_install_modal_failure_cancel_and_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # noqa: PLR0915
    source_dir = tmp_path / "source-plugin"
    source_dir.mkdir()
    (source_dir / "pyproject.toml").write_text('[project]\nname = "Fixture-Plugin"\n', encoding="utf-8")
    invalid_dir = tmp_path / "invalid"
    invalid_dir.mkdir()

    async def _run() -> None:  # noqa: PLR0915
        app_instance = support.make_textual_app()
        results: list[object] = []
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal()
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            pushed_screens: list[tuple[object, Callable[[object], None] | None]] = []

            def _capture_push(screen: object, callback: Callable[[object], None] | None = None) -> None:
                pushed_screens.append((screen, callback))

            monkeypatch.setattr(app_instance, "push_screen", _capture_push)
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-install-browse")))
            assert len(pushed_screens) == 1
            _screen, callback = pushed_screens[0]
            assert callback is not None
            callback(invalid_dir)
            assert modal._source_input().value == ""
            assert "not a Python source directory" in modal._status_lines[-1]
            callback(source_dir)
            assert modal._source_input().value == str(source_dir)
            callback(None)

            # Busy browse is ignored and cancel requests cancellation.
            modal._busy = True
            modal._open_browser()
            modal._cancellation = None
            modal.action_cancel()
            cancellation = threading.Event()
            modal._cancellation = cancellation
            modal.action_cancel()
            assert cancellation.is_set()
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="no-such-button")))
            modal._mode = "update"
            modal._busy = False
            modal._open_browser()
            assert len(pushed_screens) == 1
            modal._mode = "install"
            modal._set_busy(False)
            modal._open_browser()
            assert len(pushed_screens) == 2

            # Installer failure result.
            def _failure(source: str, **kwargs: object) -> InstallOutcome:
                del source, kwargs
                return InstallOutcome(
                    result=PluginOperationResult(False, False, "log", error="bad source"),
                    verification=None,
                    distribution_key="fixture-plugin",
                )

            monkeypatch.setattr(plugins_ui, "install_plugin_source", _failure)
            modal._append_status("line")
            modal._append_status("")
            for index in range(6):
                modal._append_status(f"line-{index}")
            modal._install_source = str(source_dir)
            modal._operation_worker(threading.Event())
            await pilot.pause()
            result = results[-1]
            assert isinstance(result, plugins_ui._PluginInstallModalResult)
            assert result.ok is False
            assert result.title == "Installation failed"
            assert result.message == "bad source"
            assert result.environment_changed is False
            assert result.output == "log"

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
        monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name, requirements=None: ())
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


def test_plugin_modal_wrappers_and_result_modal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # noqa: PLR0915
    captured: list[tuple[str, object]] = []
    monkeypatch.setattr(
        plugins_ui.service,
        "install_plugin_source",
        lambda source, **kwargs: captured.append(("install", source)) or _outcome(),
    )
    monkeypatch.setattr(
        plugins_ui.service,
        "update_plugin",
        lambda record, **kwargs: captured.append(("update", record)) or _outcome(),
    )
    source = tmp_path / "fixture-source"
    plugins_ui.install_plugin_source(str(source), cancellation=threading.Event())
    plugins_ui.update_plugin_record(_record(), cancellation=threading.Event())
    assert captured[0] == ("install", str(source))
    assert captured[1][0] == "update"

    async def _run() -> None:  # noqa: PLR0915
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            results: list[object] = []
            modal = plugins_ui._PluginResultModal(
                title="Plugin installed",
                ok=True,
                message="Plugin installed.",
                output="installer output",
            )
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-result-copy")))
            modal.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="plugin-result-close")))
            await pilot.pause()
            assert results == [None]

            failure = plugins_ui._PluginResultModal(
                title="Installation failed",
                ok=False,
                message="bad source",
            )
            failure_results: list[object] = []
            app_instance.push_screen(failure, callback=failure_results.append)
            await pilot.pause()
            failure.on_button_pressed(plugins_ui.Button.Pressed(plugins_ui.Button("", id="no-such")))
            failure.action_cancel()
            await pilot.pause()
            assert failure_results == [None]

            # Update modal completes through the worker.
            update_results: list[object] = []
            update_modal = plugins_ui._PluginInstallModal(mode="update", record=_record())
            app_instance.push_screen(update_modal, callback=update_results.append)
            await pilot.pause()
            assert update_modal.query_one("#plugin-install-confirm", plugins_ui.Button).disabled is False
            update_modal._start_operation()
            for _ in range(40):
                await pilot.pause()
                if update_results:
                    break
            assert update_results
            assert isinstance(update_results[0], plugins_ui._PluginInstallModalResult)
            assert update_results[0].title == "Plugin updated"
            assert "Plugin updated." in update_results[0].message

        # Installer exceptions and verification failures produce result payloads.
        modal3 = _WorkerInstallModal()
        modal3._install_source = str(source)

        def _raises(*args: object, **kwargs: object) -> InstallOutcome:
            raise RuntimeError("boom")

        monkeypatch.setattr(plugins_ui, "install_plugin_source", _raises)
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].title == "Installation failed"
        assert "RuntimeError: boom" in modal3.results[-1].message
        modal3._mode = "install"
        modal3._install_source = ""
        modal3._record = None
        modal3._operation_worker(threading.Event())
        assert "No plugin source selected" in modal3.results[-1].message
        modal3._install_source = str(source)

        def _platform_error(*args: object, **kwargs: object) -> InstallOutcome:
            raise plugins_ui.installer.PluginOperationError("bad metadata", output="detail")

        monkeypatch.setattr(plugins_ui, "install_plugin_source", _platform_error)
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].title == "Installation failed"
        assert modal3.results[-1].message == "bad metadata"
        assert modal3.results[-1].output == "detail"
        assert modal3.results[-1].environment_changed is False

        def _cancelled_error(*args: object, **kwargs: object) -> InstallOutcome:
            raise plugins_ui.installer.PluginOperationError("cancelled", cancelled=True)

        monkeypatch.setattr(plugins_ui, "install_plugin_source", _cancelled_error)
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].title == "Installation cancelled"
        assert modal3.results[-1].environment_changed is True

        monkeypatch.setattr(
            plugins_ui,
            "install_plugin_source",
            lambda *args, **kwargs: InstallOutcome(
                result=PluginOperationResult(True, False, "ok", changed_environment=True),
                verification=None,
                distribution_key="fixture-plugin",
            ),
        )
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].ok is True
        assert modal3.results[-1].message == "Plugin installed. Restart SattLint before running another analysis."

        monkeypatch.setattr(
            plugins_ui,
            "install_plugin_source",
            lambda *args, **kwargs: _outcome(verified=False),
        )
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].ok is False
        assert modal3.results[-1].title == "Plugin verification failed"
        assert modal3.results[-1].environment_changed is True

        cancelled_install = InstallOutcome(
            result=PluginOperationResult(
                False, True, "partial log", error="Installation was cancelled.", changed_environment=True
            ),
            verification=None,
            distribution_key="fixture-plugin",
        )
        monkeypatch.setattr(plugins_ui, "install_plugin_source", lambda *args, **kwargs: cancelled_install)
        modal3._operation_worker(threading.Event())
        assert modal3.results[-1].title == "Installation cancelled"
        assert modal3.results[-1].environment_changed is True
        assert modal3.results[-1].output == "partial log"

        # Update worker error, failure, cancellation, and verification branches.
        update_check = _WorkerInstallModal(mode="update", record=_record())
        monkeypatch.setattr(plugins_ui, "update_plugin_record", _raises)
        update_check._operation_worker(threading.Event())
        assert update_check.results[-1].title == "Update failed"
        monkeypatch.setattr(
            plugins_ui,
            "update_plugin_record",
            lambda *args, **kwargs: InstallOutcome(
                result=PluginOperationResult(False, False, "log", error="bad update"),
                verification=None,
                distribution_key="fixture-plugin",
            ),
        )
        update_check._operation_worker(threading.Event())
        assert update_check.results[-1].title == "Update failed"
        assert update_check.results[-1].message == "bad update"
        cancelled_update = InstallOutcome(
            result=PluginOperationResult(
                False, True, "partial", error="Update was cancelled.", changed_environment=True
            ),
            verification=None,
            distribution_key="fixture-plugin",
        )
        monkeypatch.setattr(plugins_ui, "update_plugin_record", lambda *args, **kwargs: cancelled_update)
        update_check._operation_worker(threading.Event())
        assert update_check.results[-1].title == "Update cancelled"
        assert update_check.results[-1].environment_changed is True
        monkeypatch.setattr(
            plugins_ui,
            "update_plugin_record",
            lambda *args, **kwargs: _outcome(verified=False),
        )
        update_check._operation_worker(threading.Event())
        assert update_check.results[-1].title == "Update verification failed"
        assert update_check.results[-1].environment_changed is True

    asyncio.run(_run())


def test_plugin_modal_start_guards_and_cancel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def _run() -> None:
        app_instance = support.make_textual_app()
        async with app_instance.run_test(size=support.MINIMUM_TERMINAL_SIZE) as pilot:
            modal = plugins_ui._PluginInstallModal()
            results: list[object] = []
            app_instance.push_screen(modal, callback=results.append)
            await pilot.pause()
            modal._busy = True
            modal._start_operation()
            modal._cancellation = None
            modal.action_cancel()
            cancellation = threading.Event()
            modal._cancellation = cancellation
            modal.action_cancel()
            assert cancellation.is_set()
            modal._busy = False
            modal._mode = "update"
            modal._record = None
            modal._start_operation()
            modal._busy = True
            modal._start_operation()
            modal._busy = False
            modal._mode = "install"
            modal._source_input().value = ""
            modal._start_operation()
            source = tmp_path / "x"
            modal._source_input().value = str(source)

            def _immediate(value: str, **kwargs: object) -> InstallOutcome:
                del kwargs
                assert value == str(source)
                return _outcome()

            monkeypatch.setattr(plugins_ui, "install_plugin_source", _immediate)
            modal._start_operation()
            for _ in range(40):
                await pilot.pause()
                if results:
                    break
            assert results
            assert modal not in app_instance.screen_stack

    asyncio.run(_run())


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
            app_instance._plugins_update_action()
            assert pushed
            callback = pushed[-1][1]
            assert callable(callback)
            callback(None)

            # Remove action passes owned namespaces and invokes callback.
            monkeypatch.setattr(plugins_ui.installer, "reverse_dependencies", lambda name, requirements=None: ())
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
