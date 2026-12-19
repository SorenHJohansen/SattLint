# pyright: reportPrivateUsage=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false
"""Installer validation, resolution previews, and process operations."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from importlib import metadata
from pathlib import Path
from typing import cast

import pytest

from sattlint.plugins import installer as installer_module
from sattlint.plugins.environment import detect_environment
from sattlint.plugins.installer import (
    PluginOperationError,
    ProcessResult,
    build_preview_from_pip_report,
    build_preview_from_uv_output,
    compare_versions,
    install_plugin,
    normalize_git_source,
    remove_plugin,
    requirement_distribution_name,
    resolve_install,
    reverse_dependencies,
    sattlint_protected_distributions,
    validate_install_request,
)
from sattlint.plugins.models import PluginEnvironment, PluginInstallRequest, PluginSourceKind
from tests.helpers.plugin_distribution import make_distribution


def _env(**overrides: object) -> PluginEnvironment:
    values: dict[str, object] = {
        "executable": "/venv/bin/python",
        "python_version": "3.13.1",
        "site_packages": "/venv/lib/site-packages",
        "environment_type": "virtual environment",
        "install_supported": True,
        "refusal_reason": "",
    }
    values.update(overrides)
    return PluginEnvironment(**values)  # type: ignore[arg-type]


def test_validate_install_request_accepts_every_source(tmp_path: Path) -> None:
    wheel = tmp_path / "plugin-1.0.whl"
    wheel.write_bytes(b"")
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (source_dir / "pyproject.toml").write_text("", encoding="utf-8")

    package = validate_install_request("package-index", " my-plugin>=1.0 ")
    git = validate_install_request("git", "git+https://example.test/repo@v1")
    web_git = validate_install_request("git", "https://github.com/owner/repo@v1")
    scp_git = validate_install_request("git", "git@github.com:owner/repo.git")
    validated_wheel = validate_install_request("wheel", str(wheel))
    directory = validate_install_request("local-directory", str(source_dir), editable=True)

    assert package.value == "my-plugin>=1.0"
    assert git.kind == "git"
    assert git.value == "git+https://example.test/repo@v1"
    assert web_git.value == "git+https://github.com/owner/repo@v1"
    assert scp_git.value == "git+ssh://git@github.com/owner/repo.git"
    assert validated_wheel.value == str(wheel.resolve())
    assert directory.editable is True
    assert directory.value == str(source_dir.resolve())


@pytest.mark.parametrize(
    ("kind", "value", "editable", "message"),
    [
        ("package-index", " ", False, "Enter a package"),
        ("package-index", "--index-url http://x", False, "valid Python package"),
        ("package-index", "pkg", True, "Editable installation applies only"),
        ("git", "ftp://example.test/repo", False, "Enter a Git URL"),
        ("git", "git+https://example.test/repo\nbad", False, "Enter a Git URL"),
        ("git", "git+https://example.test/repo", True, "Editable installation applies only"),
        ("wheel", "/missing.whl", False, "not an existing .whl file"),
        ("local-directory", "", True, "Enter a package"),
        ("local-directory", "/missing", False, "not a Python source directory"),
        ("unknown", "x", False, "Unsupported plugin source kind"),
    ],
)
def test_validate_install_request_rejects_bad_sources(
    kind: str,
    value: str,
    editable: bool,
    message: str,
    tmp_path: Path,
) -> None:
    if kind == "local-directory" and value == "":
        value = " "
    elif kind == "local-directory" and value == "/missing":
        value = str(tmp_path / "missing")
    with pytest.raises(PluginOperationError, match=message):
        validate_install_request(cast(PluginSourceKind, kind), value, editable=editable)


def test_normalize_git_source_recognizes_url_forms() -> None:
    assert normalize_git_source(" git+https://host/repo@main ") == "git+https://host/repo@main"
    assert normalize_git_source("http://host/repo") == "git+http://host/repo"
    assert normalize_git_source("ssh://git@host/repo") == "git+ssh://git@host/repo"
    assert normalize_git_source("git://host/repo") == "git+git://host/repo"
    assert normalize_git_source("git@host:owner/repo") == "git+ssh://git@host/owner/repo"
    assert normalize_git_source("git@host") is None
    assert normalize_git_source("git@host:") is None
    assert normalize_git_source("ftp://host/repo") is None


def test_requirement_and_version_helpers() -> None:
    assert requirement_distribution_name(" My.Plugin[extra]>=1.0; python_version>'3'") == "My.Plugin"
    assert requirement_distribution_name("not a requirement!") == "not"
    assert requirement_distribution_name("") == ""
    assert compare_versions("1.2.0", "1.10.0") == -1
    assert compare_versions("2.0", "1.9.9") == 1
    assert compare_versions("1.0-beta", "1.0-beta") == 0


def test_sattlint_protected_distributions_follows_transitive_requirements() -> None:
    requirements = {
        "sattlint": ("Core>=1", "!bad"),
        "core": ("Leaf>=2", "Core>=1"),
        "unrelated": ("core>=1",),
    }

    protected = sattlint_protected_distributions(requirements)

    assert protected == frozenset({"sattlint", "core", "leaf"})
    assert sattlint_protected_distributions({"sattlint": ("core", "Core>=1"), "core": ()}) == frozenset(
        {"sattlint", "core"}
    )
    assert sattlint_protected_distributions({}) == frozenset({"sattlint"})


def test_pip_report_preview_classifies_dependencies_and_protection() -> None:
    report = {
        "install": [
            {
                "requested": True,
                "metadata": {
                    "name": "My-Plugin",
                    "version": "2.0.0",
                    "requires_dist": ["newdep>=1", "updep>=1", "downdep>=1", "rich>=14", "ready>=1"],
                },
            },
            {"metadata": {"name": "newdep", "version": "1.0.0"}},
            {"metadata": {"name": "updep", "version": "2.0.0"}},
            {"metadata": {"name": "downdep", "version": "0.9.0"}},
            {"metadata": {"name": "rich", "version": "99.0.0"}},
        ]
    }
    installed = {
        "my-plugin": "1.0.0",
        "updep": "1.0.0",
        "downdep": "1.0.0",
        "rich": "14.0.0",
        "ready": "1.0.0",
    }

    preview = build_preview_from_pip_report(
        report,
        PluginInstallRequest(kind="package-index", value="my-plugin>=1"),
        installed_versions=installed,
        protected_names=frozenset({"sattlint", "rich"}),
    )

    assert preview.distribution == "My-Plugin"
    assert preview.version == "2.0.0"
    assert preview.required_dependencies == ("newdep>=1", "updep>=1", "downdep>=1", "rich>=14", "ready>=1")
    assert preview.install == ("newdep==1.0.0",)
    assert preview.upgrade == ("updep: 1.0.0 -> 2.0.0", "rich: 14.0.0 -> 99.0.0")
    assert preview.downgrade == ("downdep: 1.0.0 -> 0.9.0",)
    assert preview.satisfied_dependencies == ("ready==1.0.0",)
    assert preview.conflicts == ("rich: 14.0.0 -> 99.0.0 (SattLint runtime dependency)",)
    assert len(preview.blocked_reasons) == 1
    assert preview.can_install is False


def test_pip_report_preview_blocks_protected_target_and_uses_requested_name() -> None:
    report = {
        "install": [
            {"metadata": {"name": "dependency", "version": "1.0.0"}},
            {"metadata": {"name": "sattlint", "version": "9.0.0", "requires_dist": []}},
        ]
    }

    preview = build_preview_from_pip_report(
        report,
        PluginInstallRequest(kind="package-index", value="sattlint>=9"),
        installed_versions={},
        protected_names=frozenset({"sattlint"}),
    )

    assert preview.distribution == "sattlint"
    assert len(preview.blocked_reasons) == 1
    assert preview.install == ("dependency==1.0.0",)


@pytest.mark.parametrize(
    ("report", "message"),
    [
        ([], "invalid dependency report"),
        ({}, "no install plan"),
        ({"install": ["bad", {"metadata": {"name": 1}}]}, "no installation plan"),
    ],
)
def test_pip_report_preview_rejects_invalid_reports(report: object, message: str) -> None:
    with pytest.raises(PluginOperationError, match=message):
        build_preview_from_pip_report(report, PluginInstallRequest(kind="package-index", value="pkg"))


def test_uv_preview_parses_plan_and_blocks_protected_changes() -> None:
    output = "\n".join(
        [
            "Resolved packages",
            " + my-plugin==2.0.0",
            " + newdep==1.0.0",
            " ~ rich==99.0.0",
            " - olddep==1.0.0",
        ]
    )
    preview = build_preview_from_uv_output(
        output,
        PluginInstallRequest(kind="package-index", value="My-Plugin>=1"),
        installed_versions={"my-plugin": "1.0.0", "rich": "14.0.0"},
        protected_names=frozenset({"rich"}),
    )

    assert preview.distribution == "my-plugin"
    assert preview.version == "2.0.0"
    assert preview.install == ("newdep==1.0.0",)
    assert preview.upgrade == ("rich: 14.0.0 -> 99.0.0",)
    assert len(preview.blocked_reasons) == 1


def test_uv_preview_falls_back_to_first_plan_line_and_rejects_empty() -> None:
    preview = build_preview_from_uv_output(
        " + first-package==1.0.0",
        PluginInstallRequest(kind="git", value="git+https://example.test/repo"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview.distribution == "first-package"
    with pytest.raises(PluginOperationError, match="no installation plan"):
        build_preview_from_uv_output("nothing", PluginInstallRequest(kind="package-index", value="pkg"))


def test_uv_preview_selects_git_target_after_dependencies() -> None:
    output = "\n".join(
        [
            "Resolved packages",
            " + attrs==26.1.0",
            " + zeta-plugin @ git+file:///tmp/plugin@abc123",
        ]
    )
    preview = build_preview_from_uv_output(
        output,
        PluginInstallRequest(kind="git", value="git+file:///tmp/plugin@v1"),
        installed_versions={},
        protected_names=frozenset({"sattlint"}),
    )
    assert preview.distribution == "zeta-plugin"
    assert preview.install == ("attrs==26.1.0",)
    assert preview.version == ""


def test_uv_preview_selects_local_directory_target_by_file_url() -> None:
    preview = build_preview_from_uv_output(
        " + plugin-dep==1.0.0\n + zeta-plugin @ file:///tmp/plugin",
        PluginInstallRequest(kind="local-directory", value="/tmp/plugin"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview.distribution == "zeta-plugin"
    assert preview.install == ("plugin-dep==1.0.0",)


def test_uv_preview_git_reference_fallback_prefers_direct_reference() -> None:
    preview = build_preview_from_uv_output(
        " + attrs==26.1.0\n + other-plugin @ git+https://example.test/other",
        PluginInstallRequest(kind="git", value="git+https://example.test/requested"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview.distribution == "other-plugin"


def test_git_pip_report_selects_requested_url_after_dependencies() -> None:
    report = {
        "install": [
            {
                "metadata": {"name": "first", "version": "1.0.0"},
                "download_info": {"url": ""},
            },
            {
                "metadata": {"name": "attrs", "version": "26.1.0"},
                "download_info": {"url": "https://files.example.test/attrs.whl"},
            },
            {
                "metadata": {"name": "zeta-plugin", "version": "1.0.0", "requires_dist": []},
                "download_info": {"url": "file:///tmp/plugin"},
            },
        ]
    }
    preview = build_preview_from_pip_report(
        report,
        PluginInstallRequest(kind="git", value="git+file:///tmp/plugin@v1"),
        installed_versions={},
        protected_names=frozenset({"sattlint"}),
    )
    assert preview.distribution == "zeta-plugin"
    assert preview.install == ("first==1.0.0", "attrs==26.1.0")


def test_source_reference_matcher_rejects_empty_and_package_references() -> None:
    package_request = PluginInstallRequest(kind="package-index", value="pkg")
    git_request = PluginInstallRequest(kind="git", value="git+https://example.test/repo")
    assert installer_module._source_reference_matches(git_request, "") is False
    assert installer_module._source_reference_matches(git_request, "https://example.test/other") is False
    assert installer_module._source_reference_matches(package_request, "https://example.test/pkg") is False


def test_resolve_install_refuses_disabled_environment_and_protected_request(monkeypatch: pytest.MonkeyPatch) -> None:
    disabled = _env(install_supported=False, refusal_reason="system interpreter")
    preview = resolve_install(PluginInstallRequest(kind="package-index", value="pkg"), disabled)
    assert preview.blocked_reasons == ("system interpreter",)

    monkeypatch.setattr(installer_module, "sattlint_protected_distributions", lambda: frozenset({"sattlint"}))
    protected = resolve_install(
        PluginInstallRequest(kind="package-index", value="sattlint>=1"),
        _env(),
    )
    assert "replace a SattLint runtime distribution" in protected.blocked_reasons[0]


def test_resolve_install_uses_uv_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def _run(argv: list[str], *, cancellation: threading.Event | None = None, emit: object = None) -> ProcessResult:
        del cancellation, emit
        calls.append(list(argv))
        return ProcessResult(0, " + my-plugin==2.0.0\n + newdep==1.0.0")

    monkeypatch.setattr(installer_module, "_find_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(installer_module, "_run_process_command", _run)
    monkeypatch.setattr(installer_module, "_installed_versions", lambda: {})
    monkeypatch.setattr(installer_module, "sattlint_protected_distributions", lambda: frozenset({"sattlint"}))

    preview = resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin>=1"), _env())

    assert preview.install == ("newdep==1.0.0",)
    assert calls == [["/usr/bin/uv", "pip", "install", "--dry-run", "--python", "/venv/bin/python", "my-plugin>=1"]]

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *args, **kwargs: ProcessResult(0, "", True))
    with pytest.raises(PluginOperationError) as cancelled:
        resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())
    assert cancelled.value.cancelled is True

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *args, **kwargs: ProcessResult(2, "boom"))
    with pytest.raises(PluginOperationError, match="Dependency resolution failed: boom"):
        resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())


def test_resolve_install_uses_pip_report_file(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def _run(argv: list[str], *, cancellation: threading.Event | None = None, emit: object = None) -> ProcessResult:
        del cancellation, emit
        calls.append(list(argv))
        report_path = Path(argv[argv.index("--report") + 1])
        report_path.write_text(
            json.dumps(
                {
                    "install": [
                        {
                            "requested": True,
                            "metadata": {"name": "my-plugin", "version": "1.0.0", "requires_dist": []},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        return ProcessResult(0, "resolved")

    monkeypatch.setattr(installer_module, "_find_uv", lambda: None)
    monkeypatch.setattr(installer_module, "_run_process_command", _run)
    monkeypatch.setattr(installer_module, "_installed_versions", lambda: {})
    monkeypatch.setattr(installer_module, "sattlint_protected_distributions", lambda: frozenset({"sattlint"}))

    preview = resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())

    assert preview.distribution == "my-plugin"
    assert calls[0][:6] == ["/venv/bin/python", "-m", "pip", "install", "--dry-run", "--disable-pip-version-check"]

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *args, **kwargs: ProcessResult(0, "", True))
    with pytest.raises(PluginOperationError) as cancelled:
        resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())
    assert cancelled.value.cancelled is True

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *args, **kwargs: ProcessResult(1, "bad"))
    with pytest.raises(PluginOperationError, match="Dependency resolution failed: bad"):
        resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())

    def _no_report(argv: list[str], **kwargs: object) -> ProcessResult:
        del argv, kwargs
        return ProcessResult(0, "ok")

    monkeypatch.setattr(installer_module, "_run_process_command", _no_report)
    with pytest.raises(PluginOperationError, match="Installer report could not be read"):
        resolve_install(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())


def test_install_plugin_runs_environment_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def _run(argv: list[str], *, cancellation: threading.Event | None = None, emit: object = None) -> ProcessResult:
        del cancellation, emit
        calls.append(list(argv))
        return ProcessResult(0, "installed")

    monkeypatch.setattr(installer_module, "_run_process_command", _run)
    monkeypatch.setattr(installer_module, "_find_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(installer_module, "sattlint_protected_distributions", lambda: frozenset({"sattlint"}))

    result = install_plugin(
        PluginInstallRequest(kind="local-directory", value="/work/plugin", editable=True),
        _env(),
    )

    assert result.ok is True
    assert result.changed_environment is True
    assert calls == [["/usr/bin/uv", "pip", "install", "--python", "/venv/bin/python", "-e", "/work/plugin"]]

    monkeypatch.setattr(installer_module, "_find_uv", lambda: None)
    install_plugin(PluginInstallRequest(kind="package-index", value="my-plugin"), _env())
    assert calls[-1][:4] == ["/venv/bin/python", "-m", "pip", "install"]


def test_install_plugin_reports_refusal_protection_cancel_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    disabled = _env(install_supported=False, refusal_reason="refused")
    assert install_plugin(PluginInstallRequest(kind="package-index", value="pkg"), disabled).error == "refused"

    monkeypatch.setattr(installer_module, "sattlint_protected_distributions", lambda: frozenset({"sattlint"}))
    protected = install_plugin(PluginInstallRequest(kind="package-index", value="sattlint"), _env())
    assert protected.ok is False
    assert "replace a SattLint runtime distribution" in protected.error

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *a, **k: ProcessResult(0, "", True))
    cancelled = install_plugin(PluginInstallRequest(kind="package-index", value="pkg"), _env())
    assert cancelled.cancelled is True
    assert "cancelled" in cancelled.error

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *a, **k: ProcessResult(3, ""))
    failed = install_plugin(PluginInstallRequest(kind="package-index", value="pkg"), _env())
    assert failed.ok is False
    assert "exited with 3" in failed.error


def test_remove_plugin_checks_reverse_dependencies_and_runs_uninstaller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def _run(argv: list[str], *, cancellation: threading.Event | None = None, emit: object = None) -> ProcessResult:
        del cancellation, emit
        calls.append(list(argv))
        return ProcessResult(0, "removed")

    monkeypatch.setattr(installer_module, "_run_process_command", _run)
    monkeypatch.setattr(installer_module, "_find_uv", lambda: "/usr/bin/uv")
    blocked = remove_plugin(
        "My-Plugin",
        _env(),
        requirements={"other-plugin": ("my-plugin>=1",)},
    )
    assert blocked.ok is False
    assert "other-plugin" in blocked.error

    ok = remove_plugin("My-Plugin", _env(), requirements={})
    assert ok.ok is True
    assert calls == [["/usr/bin/uv", "pip", "uninstall", "--python", "/venv/bin/python", "My-Plugin"]]

    monkeypatch.setattr(installer_module, "_find_uv", lambda: None)
    remove_plugin("My-Plugin", _env(), requirements={})
    assert calls[-1][:4] == ["/venv/bin/python", "-m", "pip", "uninstall"]

    monkeypatch.setattr(installer_module, "_run_process_command", lambda *a, **k: ProcessResult(0, "", True))
    assert remove_plugin("My-Plugin", _env(), requirements={}).cancelled is True
    monkeypatch.setattr(installer_module, "_run_process_command", lambda *a, **k: ProcessResult(1, "no"))
    failed = remove_plugin("My-Plugin", _env(), requirements={})
    assert failed.ok is False and failed.error == "no"


def test_remove_plugin_refuses_disabled_environment() -> None:
    disabled = _env(install_supported=False, refusal_reason="refused")
    result = remove_plugin("pkg", disabled, requirements={})
    assert result.ok is False
    assert result.error == "refused"


def test_reverse_dependencies_uses_installed_requirements(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        installer_module,
        "installed_requirements",
        lambda: {"a": ("my-plugin>=1",), "my-plugin": ("dep",), "b": ("other",)},
    )
    assert reverse_dependencies("My_Plugin") == ("a",)


def test_process_runner_streams_sanitizes_and_handles_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    emitted: list[str] = []
    result = installer_module._run_process_command(
        [sys.executable, "-c", "print('hello'); print('https://u:p@host/x')"],
        emit=emitted.append,
    )
    assert result.returncode == 0
    assert result.output == "hello\nhttps://***@host/x"
    assert emitted == ["hello", "https://***@host/x"]

    missing = installer_module._run_process_command(["/definitely/missing/binary"])
    assert missing.returncode == 127
    assert missing.output

    silent = installer_module._run_process_command(
        [sys.executable, "-c", "import time; time.sleep(0.1); print('done')"]
    )
    assert silent.returncode == 0
    assert silent.output == "done"

    quiet_process = installer_module._run_process_command([sys.executable, "-c", "import time; time.sleep(0.15)"])
    assert quiet_process.returncode == 0
    assert quiet_process.output == ""

    fallback_report = {
        "install": [
            {"metadata": {"name": "first", "version": "1.0"}},
            {"metadata": {"name": "second", "version": "2.0"}},
        ]
    }
    git_preview = build_preview_from_pip_report(
        fallback_report,
        PluginInstallRequest(kind="git", value="git+https://example.test/repo"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert git_preview.distribution == "first"


def test_process_runner_cancels_running_process() -> None:
    cancellation = threading.Event()

    def _emit(line: str) -> None:
        if line == "ready":
            cancellation.set()

    result = installer_module._run_process_command(
        [sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
        cancellation=cancellation,
        emit=_emit,
    )
    assert result.cancelled is True
    assert "ready" in result.output


def test__detect_environment_default_uses_current_process() -> None:
    environment = detect_environment()
    assert environment.executable
    assert environment.python_version


def test_installed_versions_and_entry_metadata_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    distributions = [make_distribution("My-Plugin", version="2.0"), make_distribution("")]
    monkeypatch.setattr(metadata, "distributions", lambda: tuple(distributions))
    assert installer_module._installed_versions() == {"my-plugin": "2.0"}

    assert installer_module._entry_metadata({"metadata": []}) is None
    assert installer_module._entry_metadata("not a mapping") is None

    report = {
        "install": [
            {"metadata": {"name": "dep", "version": "1.0"}},
            {"metadata": {"name": "other", "version": "2.0"}},
        ]
    }
    preview = build_preview_from_pip_report(
        report,
        PluginInstallRequest(kind="package-index", value="missing"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview.distribution == "dep"


def test_preview_skips_same_version_and_unmet_requirements() -> None:
    report = {
        "install": [
            {
                "requested": True,
                "metadata": {
                    "name": "my-plugin",
                    "version": "1.0.0",
                    "requires_dist": ["same>=1", "unmet>=1", "ready>=1"],
                },
            },
            {"metadata": {"name": "same", "version": "1.0.0"}},
        ]
    }
    preview = build_preview_from_pip_report(
        report,
        PluginInstallRequest(kind="package-index", value="my-plugin"),
        installed_versions={"same": "1.0.0", "ready": "1.0.0"},
        protected_names=frozenset(),
    )
    assert preview.install == ()
    assert preview.upgrade == ()
    assert preview.satisfied_dependencies == ("ready==1.0.0",)


def test_uv_preview_package_request_without_matching_name() -> None:
    preview = build_preview_from_uv_output(
        " + first==1.0\n + second==2.0",
        PluginInstallRequest(kind="package-index", value="requested"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview.distribution == "first"
    preview_named = build_preview_from_uv_output(
        " + first==1.0\n + requested==2.0",
        PluginInstallRequest(kind="package-index", value="requested"),
        installed_versions={},
        protected_names=frozenset(),
    )
    assert preview_named.distribution == "requested"


def test_validate_wheel_rejects_editable(tmp_path: Path) -> None:
    wheel = tmp_path / "x.whl"
    wheel.write_bytes(b"")
    with pytest.raises(PluginOperationError, match="Editable installation applies only"):
        validate_install_request("wheel", str(wheel), editable=True)


def test_process_runner_handles_no_stdout_preexisting_cancel_and_slow_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminate_calls: list[bool] = []
    monkeypatch.setattr(
        installer_module,
        "terminate_process_tree",
        lambda process, force=False: terminate_calls.append(force),
    )

    class _FakeProcess:
        def __init__(self, *, stdout: object, poll_values: list[object] | None = None) -> None:
            self.stdout = stdout
            self.returncode: int | None = 0
            self._poll_values = poll_values or [0]
            self._wait_calls = 0

        def poll(self) -> object:
            if len(self._poll_values) > 1:
                return self._poll_values.pop(0)
            return self._poll_values[0]

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self._wait_calls += 1
            self.returncode = 0
            return 0

    class _FakeTimeoutProcess(_FakeProcess):
        def __init__(self) -> None:
            super().__init__(stdout=None, poll_values=[None])

        def wait(self, timeout: float | None = None) -> int:
            self._wait_calls += 1
            if self._wait_calls == 1:
                raise subprocess.TimeoutExpired("cmd", 2)
            self.returncode = -9
            return -9

    # No stdout pipe.
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _FakeProcess(stdout=None))
    result = installer_module._run_process_command(["x"])
    assert result.returncode == 0

    # Cancellation set before the first loop iteration.
    event = threading.Event()
    event.set()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _FakeProcess(stdout=None))
    cancelled = installer_module._run_process_command(["x"], cancellation=event)
    assert cancelled.cancelled is True

    # Process wait timeout escalates to kill.
    slow = _FakeTimeoutProcess()

    class _SlowStdout:
        def __iter__(self) -> object:
            return iter(())

    slow.stdout = _SlowStdout()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: slow)
    timed = installer_module._run_process_command(["x"])
    assert timed.returncode == -9
    assert terminate_calls


def test_directory_distribution_name_reads_pyproject(tmp_path: Path) -> None:
    source = tmp_path / "plugin-source"
    source.mkdir()
    (source / "pyproject.toml").write_text('[project]\nname = "My-Analyzers"\n', encoding="utf-8")
    assert installer_module.directory_distribution_name(source) == "My-Analyzers"

    (source / "pyproject.toml").write_text("[project]\ndependencies = []\n", encoding="utf-8")
    with pytest.raises(PluginOperationError, match=r"does not declare \[project\].name"):
        installer_module.directory_distribution_name(source)

    (source / "pyproject.toml").write_text("[build-system]\nrequires = []\n", encoding="utf-8")
    with pytest.raises(PluginOperationError, match=r"does not declare \[project\].name"):
        installer_module.directory_distribution_name(source)

    missing = tmp_path / "missing"
    missing.mkdir()
    with pytest.raises(PluginOperationError, match=r"no readable pyproject\.toml"):
        installer_module.directory_distribution_name(missing)
