# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Plugin verification subprocesses and high-level management service."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers.plugin import clear_registered_plugin_analyzers
from sattlint.plugins import installer as installer_module
from sattlint.plugins import service as service_module
from sattlint.plugins import state as state_module
from sattlint.plugins import verification as verification_module
from sattlint.plugins.models import (
    ManagedInstallation,
    PluginAnalyzerInfo,
    PluginEnvironment,
    PluginInstallRequest,
    PluginOperationResult,
    PluginRecord,
    PluginSource,
    PluginVerificationResult,
    ResolutionPreview,
)
from sattlint.plugins.service import InstallOutcome
from sattlint.plugins.verification import (
    main,
    parse_verification_output,
    verify_distribution_in_process,
    verify_installed_distribution,
)
from tests.helpers.plugin_distribution import make_distribution


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    clear_registered_plugin_analyzers()
    yield
    clear_registered_plugin_analyzers()


def _env() -> PluginEnvironment:
    return PluginEnvironment(
        executable="/venv/bin/python",
        python_version="3.13.1",
        site_packages="/venv/lib/site-packages",
        environment_type="virtual environment",
        install_supported=True,
    )


def _payload(
    *, ok: bool = True, analyzers: list[dict[str, object]] | None = None, errors: list[str] | None = None
) -> str:
    return json.dumps(
        {
            "ok": ok,
            "analyzers": analyzers
            if analyzers is not None
            else [
                {
                    "key": "owned-one",
                    "name": "Owned one",
                    "category": "heuristic",
                    "description": "Description.",
                    "scope": "per-target",
                    "version": "1.0.0",
                    "settings_namespaces": ["my-plugin"],
                }
            ],
            "errors": errors or [],
        }
    )


def test_parse_verification_output_reads_payload_and_errors() -> None:
    result = parse_verification_output("log line\n" + _payload())
    assert result.ok is True
    assert [analyzer.key for analyzer in result.analyzers] == ["owned-one"]
    assert result.analyzers[0].settings_namespaces == ("my-plugin",)

    failed = parse_verification_output(_payload(ok=False, analyzers=[{"key": ""}], errors=["broken"]))
    assert failed.ok is False
    assert failed.errors == ("broken",)
    assert failed.analyzers == ()

    assert parse_verification_output(_payload(ok=False)).ok is False
    assert parse_verification_output("not json\n{broken}\n").ok is False
    assert parse_verification_output("[]").ok is False
    missing = parse_verification_output("", stderr="secret token ghp_abcdef")
    assert "***" in missing.errors[0]
    assert missing.ok is False

    odd = parse_verification_output(
        json.dumps(
            {
                "ok": True,
                "analyzers": ["bad", {"key": "x", "name": "X"}],
                "errors": "not-a-list",
            }
        )
    )
    assert odd.ok is True
    assert odd.analyzers[0].settings_namespaces == ()
    assert [analyzer.key for analyzer in odd.analyzers] == ["x"]

    no_list = parse_verification_output(json.dumps({"ok": True, "analyzers": "bad", "errors": []}))
    assert no_list.ok is True
    assert no_list.analyzers == ()


def test_verify_distribution_in_process_loads_only_the_named_distribution() -> None:
    owned = make_distribution(
        "Fixture-Plugin",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
    )
    other = make_distribution(
        "Other-Plugin",
        entry_points=(("other", "tests.helpers.analyzer_plugin_fixture:register"),),
    )
    entries = (*owned.entry_points, *other.entry_points)

    result = verify_distribution_in_process("Fixture_Plugin", discovered_entry_points=entries)

    assert result.ok is True
    assert [analyzer.key for analyzer in result.analyzers] == ["owned-one", "owned-two"]
    assert result.analyzers[0].settings_namespaces == ("my-plugin",)
    assert result.analyzers[1].scope == "per-run"
    assert {spec.key for spec in plugin_module.get_registered_plugin_analyzers()} == {"owned-one", "owned-two"}


def test_verify_distribution_in_process_reports_failures() -> None:
    missing = verify_distribution_in_process("Missing-Plugin", discovered_entry_points=())
    assert missing.ok is False
    assert "No sattlint.analyzers entry points" in missing.errors[0]

    failing = make_distribution(
        "Failing-Plugin",
        entry_points=(("broken", "tests.helpers.plugin_management_fixture:register_partial_failure"),),
    )
    failed = verify_distribution_in_process("Failing-Plugin", discovered_entry_points=failing.entry_points)
    assert failed.ok is False
    assert "late registration failure" in failed.errors[0]

    original = verification_module.entry_points

    def _broken_discovery(*, group: str) -> object:
        del group
        raise RuntimeError("metadata failed")

    verification_module.entry_points = _broken_discovery  # type: ignore[assignment]
    try:
        discovered = verify_distribution_in_process("Any-Plugin")
    finally:
        verification_module.entry_points = original
    assert discovered.ok is False
    assert "Could not read entry points" in discovered.errors[0]


def test_verify_installed_distribution_runs_child_and_handles_process_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def _run(command: list[str], **kwargs: object) -> SimpleNamespace:
        del kwargs
        calls.append(command)
        return SimpleNamespace(stdout=_payload(), stderr="")

    monkeypatch.setattr(verification_module.subprocess, "run", _run)
    result = verify_installed_distribution("Fixture-Plugin", executable="/venv/bin/python")
    assert result.ok is True
    assert calls[0][:4] == ["/venv/bin/python", "-P", "-m", "sattlint.plugins.verification"]

    def _timeout(command: list[str], **kwargs: object) -> SimpleNamespace:
        del command, kwargs
        raise subprocess.TimeoutExpired("cmd", 120)

    monkeypatch.setattr(verification_module.subprocess, "run", _timeout)
    timed_out = verify_installed_distribution("Fixture-Plugin")
    assert timed_out.ok is False
    assert "could not run" in timed_out.errors[0]


def test_verification_main_usage_and_result(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main([]) == 1
    assert "Usage" in json.loads(capsys.readouterr().out)["errors"][0]

    monkeypatch.setattr(
        verification_module,
        "verify_distribution_in_process",
        lambda name: PluginVerificationResult(
            ok=True,
            analyzers=(
                PluginAnalyzerInfo(
                    key="owned-one",
                    name="Owned one",
                    category="heuristic",
                    description="",
                    scope="per-target",
                    version="1",
                    settings_namespaces=("my-plugin",),
                ),
            ),
        ),
    )
    assert main(["Fixture-Plugin"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["analyzers"][0]["key"] == "owned-one"

    monkeypatch.setattr(
        verification_module,
        "verify_distribution_in_process",
        lambda name: PluginVerificationResult(ok=False, errors=("broken",)),
    )
    assert main(["Fixture-Plugin"]) == 1
    assert json.loads(capsys.readouterr().out)["errors"] == ["broken"]


def test_service_install_records_managed_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    verified = PluginVerificationResult(
        ok=True,
        analyzers=(
            PluginAnalyzerInfo(
                key="owned-one",
                name="Owned one",
                category="heuristic",
                description="",
                scope="per-target",
                version="1.0",
                settings_namespaces=("my-plugin",),
            ),
        ),
    )
    calls: list[str] = []
    monkeypatch.setattr(
        installer_module,
        "resolve_install",
        lambda request, *a, **k: ResolutionPreview(
            distribution="Fixture-Plugin",
            version="1.0.0",
            source=request.as_source(),
        ),
    )
    monkeypatch.setattr(
        installer_module,
        "install_plugin",
        lambda *a, **k: PluginOperationResult(True, False, "ok", changed_environment=True),
    )
    monkeypatch.setattr(
        verification_module,
        "verify_installed_distribution",
        lambda name, **kwargs: calls.append(name) or verified,
    )

    outcome = service_module.install_plugin_request(
        PluginInstallRequest(kind="package-index", value="fixture-plugin>=1"),
        "Fixture-Plugin",
        environment=_env(),
    )

    assert outcome.result.ok is True
    assert outcome.verification is verified
    assert outcome.distribution_key == "fixture-plugin"
    assert calls == ["Fixture-Plugin"]
    installations = state_module.load_plugin_state().installations
    assert len(installations) == 1
    assert installations[0].distribution_key == "fixture-plugin"
    assert installations[0].source.kind == "package-index"
    assert installations[0].settings_namespaces == ("my-plugin",)

    monkeypatch.setattr(
        installer_module,
        "install_plugin",
        lambda *a, **k: PluginOperationResult(False, False, "", error="failed"),
    )
    failed = service_module.install_plugin_request(
        PluginInstallRequest(kind="package-index", value="fixture-plugin"),
        "Fixture-Plugin",
        environment=_env(),
    )
    assert failed.result.ok is False
    assert failed.verification is None


def test_service_install_reports_resolution_failure_and_blocks_protected_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = PluginInstallRequest(kind="package-index", value="fixture-plugin")

    def _resolution_failed(*args: object, **kwargs: object) -> ResolutionPreview:
        del args, kwargs
        raise installer_module.PluginOperationError("resolution failed", output="resolver log")

    monkeypatch.setattr(installer_module, "resolve_install", _resolution_failed)
    failed = service_module.install_plugin_request(request, "Fixture-Plugin", environment=_env())
    assert failed.result.ok is False
    assert failed.result.error == "resolution failed"
    assert failed.result.output == "resolver log"

    monkeypatch.setattr(
        installer_module,
        "resolve_install",
        lambda *args, **kwargs: ResolutionPreview(
            distribution="Fixture-Plugin",
            version="1.0.0",
            source=request.as_source(),
            blocked_reasons=("protected dependency change",),
        ),
    )
    installed: list[object] = []
    monkeypatch.setattr(
        installer_module,
        "install_plugin",
        lambda *args, **kwargs: installed.append(args) or PluginOperationResult(True, False, "ok"),
    )
    blocked = service_module.install_plugin_request(request, "Fixture-Plugin", environment=_env())
    assert blocked.result.ok is False
    assert blocked.result.error == "protected dependency change"
    assert installed == []


def test_service_blocks_protected_local_and_update_installs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = tmp_path / "plugin-source"
    source.mkdir()
    (source / "pyproject.toml").write_text('[project]\nname = "sattlint"\n', encoding="utf-8")
    installed: list[object] = []

    def _blocked(request: PluginInstallRequest, *args: object, **kwargs: object) -> ResolutionPreview:
        del args, kwargs
        return ResolutionPreview(
            distribution=request.value,
            version="",
            source=request.as_source(),
            blocked_reasons=("Cannot replace SattLint runtime dependency.",),
        )

    monkeypatch.setattr(installer_module, "resolve_install", _blocked)
    monkeypatch.setattr(
        installer_module,
        "install_plugin",
        lambda *args, **kwargs: installed.append(args) or PluginOperationResult(True, False, "ok"),
    )
    local = service_module.install_directory_plugin(source, environment=_env())
    assert local.result.ok is False
    assert "Cannot replace SattLint" in local.result.error

    record = PluginRecord(
        distribution="Fixture-Plugin",
        distribution_key="fixture-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="package-index", value="fixture-plugin"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="update-available",
        enabled=True,
        loaded=True,
    )
    update = service_module.update_plugin(record, environment=_env())
    assert update.result.ok is False
    assert "Cannot replace SattLint" in update.result.error
    assert installed == []


def test_service_install_directory_reports_validation_failure(tmp_path: Path) -> None:
    failed = service_module.install_directory_plugin(tmp_path, environment=_env())
    assert failed.result.ok is False
    assert "not a Python source directory" in failed.result.error


def test_service_install_plugin_request_uses_provided_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    preview = ResolutionPreview(
        distribution="Fixture-Plugin",
        version="1.0.0",
        source=PluginSource(kind="git", value="git+https://example.test/repo"),
    )
    request = PluginInstallRequest(kind="git", value="git+https://example.test/repo")
    monkeypatch.setattr(
        installer_module,
        "resolve_install",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("preview should be reused")),
    )
    monkeypatch.setattr(
        installer_module,
        "install_plugin",
        lambda *args, **kwargs: PluginOperationResult(True, False, "ok", changed_environment=True),
    )
    monkeypatch.setattr(
        verification_module,
        "verify_installed_distribution",
        lambda name, **kwargs: PluginVerificationResult(ok=True),
    )
    outcome = service_module.install_plugin_request(request, "Fixture-Plugin", preview=preview, environment=_env())
    assert outcome.result.ok is True
    assert outcome.distribution_key == "fixture-plugin"


def test_service_install_git_plugin_resolves_name_and_handles_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    preview = ResolutionPreview(
        distribution="Git-Plugin",
        version="1.0.0",
        source=PluginSource(kind="git", value="git+https://github.com/owner/repo"),
    )
    outcome = InstallOutcome(
        result=PluginOperationResult(True, False, "ok", changed_environment=True),
        verification=None,
        distribution_key="git-plugin",
    )

    def _resolve(request: PluginInstallRequest, **kwargs: object) -> ResolutionPreview:
        del kwargs
        calls.append(("resolve", request.value))
        return preview

    def _install(request: PluginInstallRequest, name: str, **kwargs: object) -> InstallOutcome:
        del kwargs
        calls.append(("install", f"{request.value}|{name}"))
        return outcome

    monkeypatch.setattr(installer_module, "resolve_install", _resolve)
    monkeypatch.setattr(service_module, "install_plugin_request", _install)
    assert service_module.install_git_plugin("https://github.com/owner/repo", environment=_env()) is outcome
    assert calls == [
        ("resolve", "git+https://github.com/owner/repo"),
        ("install", "git+https://github.com/owner/repo|Git-Plugin"),
    ]

    blocked = ResolutionPreview(
        distribution="Bad-Plugin",
        version="1.0.0",
        source=preview.source,
        blocked_reasons=("blocked dependency",),
    )
    monkeypatch.setattr(installer_module, "resolve_install", lambda *args, **kwargs: blocked)
    refused = service_module.install_git_plugin("git+https://github.com/owner/repo", environment=_env())
    assert refused.result.ok is False
    assert refused.result.error == "blocked dependency"
    assert refused.distribution_key == "bad-plugin"

    def _cancelled(*args: object, **kwargs: object) -> ResolutionPreview:
        del args, kwargs
        raise installer_module.PluginOperationError("cancelled resolution", cancelled=True, output="partial log")

    monkeypatch.setattr(installer_module, "resolve_install", _cancelled)
    failed = service_module.install_git_plugin("git+https://github.com/owner/repo", environment=_env())
    assert failed.result.ok is False
    assert failed.result.cancelled is True
    assert failed.result.output == "partial log"
    assert failed.result.error == "cancelled resolution"

    invalid = service_module.install_git_plugin("ftp://invalid.test/repo", environment=_env())
    assert invalid.result.ok is False
    assert "Git URL" in invalid.result.error


def test_service_install_plugin_source_dispatches_by_source(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    outcome = InstallOutcome(
        result=PluginOperationResult(True, False, "ok", changed_environment=True),
        verification=None,
        distribution_key="fixture-plugin",
    )
    monkeypatch.setattr(
        service_module,
        "install_git_plugin",
        lambda source, **kwargs: calls.append(("git", source)) or outcome,
    )
    monkeypatch.setattr(
        service_module,
        "install_directory_plugin",
        lambda source, **kwargs: calls.append(("directory", source)) or outcome,
    )
    assert service_module.install_plugin_source("https://github.com/owner/repo", environment=_env()) is outcome
    assert service_module.install_plugin_source("git@github.com:owner/repo.git", environment=_env()) is outcome
    assert service_module.install_plugin_source(" /work/plugin ", environment=_env()) is outcome
    assert calls == [
        ("git", "https://github.com/owner/repo"),
        ("git", "git@github.com:owner/repo.git"),
        ("directory", "/work/plugin"),
    ]


def test_service_update_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    package_record = PluginRecord(
        distribution="Fixture-Plugin",
        distribution_key="fixture-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="package-index", value="fixture-plugin"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="update-available",
        enabled=True,
        loaded=True,
    )
    git_record = PluginRecord(
        distribution="Git-Plugin",
        distribution_key="git-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="git", value="git+https://example.test/repo"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="active",
        enabled=True,
        loaded=True,
    )

    assert service_module.update_request_for(package_record) == PluginInstallRequest(
        kind="package-index", value="Fixture-Plugin"
    )
    assert service_module.update_request_for(git_record) is None

    preview = ResolutionPreview(
        distribution="Fixture-Plugin",
        version="2.0.0",
        source=PluginSource(kind="package-index", value="Fixture-Plugin"),
    )
    monkeypatch.setattr(installer_module, "resolve_install", lambda *a, **k: preview)
    assert service_module.preview_update(package_record, environment=_env()) is preview

    with pytest.raises(installer_module.PluginOperationError, match="cannot be updated automatically"):
        service_module.preview_update(git_record, environment=_env())

    invalid = service_module.update_plugin(git_record, environment=_env())
    assert invalid.result.ok is False
    assert "cannot be updated automatically" in invalid.result.error

    outcome = service_module.InstallOutcome(
        result=PluginOperationResult(True, False, "ok", changed_environment=True),
        verification=None,
        distribution_key="fixture-plugin",
    )
    monkeypatch.setattr(service_module, "install_plugin_request", lambda *a, **k: outcome)
    assert service_module.update_plugin(package_record, environment=_env()) is outcome


def test_service_remove_disables_and_checks_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    record = PluginRecord(
        distribution="Fixture-Plugin",
        distribution_key="fixture-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="package-index", value="fixture-plugin"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="active",
        enabled=True,
        loaded=True,
    )
    state_module.record_managed_installation(
        ManagedInstallation(
            distribution="Fixture-Plugin",
            distribution_key="fixture-plugin",
            source=PluginSource(kind="package-index", value="fixture-plugin"),
        )
    )
    monkeypatch.setattr(
        installer_module,
        "remove_plugin",
        lambda *a, **k: PluginOperationResult(True, False, "removed", changed_environment=True),
    )
    result = service_module.remove_plugin_record(record, environment=_env())
    assert result.ok is True
    assert state_module.load_plugin_state().installations == ()

    state_module.record_managed_installation(
        ManagedInstallation(
            distribution="Fixture-Plugin",
            distribution_key="fixture-plugin",
            source=PluginSource(kind="package-index", value="fixture-plugin"),
        )
    )
    monkeypatch.setattr(
        installer_module,
        "remove_plugin",
        lambda *a, **k: PluginOperationResult(False, False, "", error="blocked"),
    )
    failed_remove = service_module.remove_plugin_record(record, environment=_env())
    assert failed_remove.ok is False
    assert len(state_module.load_plugin_state().installations) == 1
    state_module.remove_managed_installation("Fixture-Plugin")

    failed_state = service_module.set_plugin_disabled("Fixture-Plugin", True)
    assert failed_state.disabled == frozenset({"fixture-plugin"})

    second = PluginRecord(
        distribution="Second-Plugin",
        distribution_key="second-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="package-index", value="second-plugin"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="active",
        enabled=True,
        loaded=True,
    )
    git = PluginRecord(
        distribution="Git-Plugin",
        distribution_key="git-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(kind="git", value="git+https://example.test/repo"),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="active",
        enabled=True,
        loaded=True,
    )
    updates = service_module.check_updates(
        [record, second, git],
        preview_fn=lambda item: ResolutionPreview(
            distribution=item.distribution,
            version="2.0.0" if item.distribution == "Fixture-Plugin" else "0.5.0",
            source=item.source,
        ),
    )
    assert updates.updates == (("fixture-plugin", "2.0.0"),)
    assert updates.errors == ()
    assert updates.as_mapping() == {"fixture-plugin": "2.0.0"}

    def _raising_preview(item: PluginRecord) -> ResolutionPreview:
        raise installer_module.PluginOperationError(f"network failed for {item.distribution}")

    erred = service_module.check_updates([record], preview_fn=_raising_preview)
    assert erred.updates == ()
    assert "network failed" in erred.errors[0]

    plain_update = service_module.check_updates(
        [record],
        preview_fn=lambda item: ResolutionPreview(
            distribution=item.distribution,
            version="1.0.0",
            source=item.source,
        ),
    )
    assert plain_update.updates == ()


def test_cli_missing_plugin_analyzer_explains_plugin_state(monkeypatch: pytest.MonkeyPatch) -> None:
    from sattlint.cli import commands as commands_module  # noqa: PLC0415
    from sattlint.cli._output import CliError  # noqa: PLC0415

    monkeypatch.setattr(
        "sattlint.plugins.inventory.explain_missing_analyzers",
        lambda keys: (f"Analyzer {keys[0]!r} belongs to plugin 'x', which is disabled.",),
    )
    with pytest.raises(CliError) as excinfo:
        commands_module._resolve_analyzer_keys(("missing-key",))
    assert "belongs to plugin 'x', which is disabled" in excinfo.value.message


def test_service_install_directory_plugin_reads_pyproject_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = tmp_path / "plugin-source"
    source.mkdir()
    (source / "pyproject.toml").write_text('[project]\nname = "Fixture-Plugin"\n', encoding="utf-8")
    captured: list[tuple[str, str]] = []
    monkeypatch.setattr(
        service_module,
        "install_plugin_request",
        lambda request, name, **kwargs: (
            captured.append((request.value, name))
            or InstallOutcome(
                result=PluginOperationResult(True, False, "ok", changed_environment=True),
                verification=None,
                distribution_key="fixture-plugin",
            )
        ),
    )
    outcome = service_module.install_directory_plugin(source, environment=_env(), cancellation=None, emit=None)
    assert outcome.result.ok is True
    assert captured == [(str(source.resolve()), "Fixture-Plugin")]
